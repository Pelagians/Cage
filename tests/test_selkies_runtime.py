from __future__ import annotations

import base64
import copy
import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

from artifact.bundle import create_bundle
from artifact.graph import build_execution_graph
from artifact.kube import create_kube_export_plan
from artifact.oci import create_oci_export_plan
from core.manifest import Manifest, ManifestError
from runtime.launcher import build_run_plan
from tests.bundle_fixtures import materialize_runnable_prefix

ROOT = Path(__file__).resolve().parents[1]
APP = {
    "schemaVersion": "cage.app/v0",
    "name": "selkies-demo",
    "version": "1.0.0",
    "runtime": {
        "provider": "wine",
        "version": "11.0",
        "network": "bridge",
        "wineGraphics": "xwayland",
    },
    "launch": {"entrypoint": "C:/Windows/notepad.exe"},
}


def _selkies_receipt(image: str, *, mode: str = "selkies") -> dict:
    return {
        "schemaVersion": "cage.oci-image-verification/v0",
        "success": True,
        "valid": True,
        "imageRef": image,
        "errors": [],
        "checks": [{"id": "graphics", "ok": True}],
        "artifactMetadata": {"imageGraphics": mode},
    }


class WineGraphicsContractTests(unittest.TestCase):
    def test_manifest_records_explicit_wine_graphics_mode(self):
        for mode in ("xwayland", "wayland"):
            with self.subTest(mode=mode):
                data = copy.deepcopy(APP)
                data["runtime"]["wineGraphics"] = mode
                manifest = Manifest.from_dict(data)
                self.assertEqual(manifest.runtime.wine_graphics, mode)
                self.assertEqual(manifest.to_dict()["runtime"]["wineGraphics"], mode)

    def test_manifest_rejects_unknown_wine_graphics_mode(self):
        data = copy.deepcopy(APP)
        data["runtime"]["wineGraphics"] = "automatic"
        with self.assertRaisesRegex(ManifestError, "runtime.wineGraphics"):
            Manifest.from_dict(data)

    def test_native_wayland_rejects_umu_until_proton_driver_is_proven(self):
        data = copy.deepcopy(APP)
        data["runtime"].update(
            {
                "provider": "umu-proton-ge",
                "version": "GE-Proton11-1",
                "wineGraphics": "wayland",
            }
        )
        with self.assertRaisesRegex(ManifestError, "native Wayland"):
            Manifest.from_dict(data)

    def test_graph_records_wayland_session_and_wine_driver(self):
        graph = build_execution_graph(Manifest.from_dict(APP))
        self.assertEqual(graph["graphics"]["supportedModes"], ["headless", "selkies"])
        self.assertEqual(graph["graphics"]["sessionBackend"], "wayland")
        self.assertEqual(graph["graphics"]["compositor"], "labwc")
        self.assertEqual(graph["graphics"]["wineGraphics"], "xwayland")


class SelkiesRunPlanTests(unittest.TestCase):
    def _bundle(self, tmp: str) -> Path:
        return create_bundle(Manifest.from_dict(APP), Path(tmp), dry_run=True)

    def test_selkies_plan_publishes_only_https_and_inherits_init(self):
        with tempfile.TemporaryDirectory() as tmp:
            plan = build_run_plan(
                self._bundle(tmp),
                graphics="selkies",
                engine="docker",
                network="bridge",
                selkies_port=3443,
                allow_non_runnable=True,
            )
        argv = plan["container"]["argv"]
        self.assertIn("127.0.0.1:3443:3001", argv)
        self.assertNotIn("5900", " ".join(argv))
        self.assertNotIn("6080", " ".join(argv))
        self.assertEqual(argv[-1], plan["runtime"]["image"])
        self.assertEqual(plan["graphics"]["httpsPort"], 3443)
        self.assertEqual(plan["graphics"]["wineGraphics"], "xwayland")
        self.assertEqual(
            plan["container"]["environment"]["CAGE_SESSION_MODE"], "selkies"
        )
        self.assertEqual(
            plan["container"]["environment"]["CAGE_WINE_GRAPHICS"], "xwayland"
        )

    def test_native_wayland_rejects_headless_run_and_export(self):
        data = copy.deepcopy(APP)
        data["runtime"]["wineGraphics"] = "wayland"
        data["runtime"]["network"] = "bridge"
        with tempfile.TemporaryDirectory() as tmp:
            bundle = create_bundle(Manifest.from_dict(data), Path(tmp), dry_run=True)
            materialize_runnable_prefix(bundle, entrypoint=APP["launch"]["entrypoint"])
            with self.assertRaisesRegex(Exception, "requires graphics selkies"):
                build_run_plan(
                    bundle,
                    graphics="headless",
                    engine="docker",
                    allow_non_runnable=True,
                )
            with self.assertRaisesRegex(Exception, "requires graphics selkies"):
                create_oci_export_plan(
                    bundle, tag="cage-demo:headless", graphics="headless"
                )

    def test_selkies_port_is_bounded(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = self._bundle(tmp)
            for port in (0, 1.5, 65536, True):
                with (
                    self.subTest(port=port),
                    self.assertRaisesRegex(Exception, "between 1 and 65535"),
                ):
                    build_run_plan(
                        bundle,
                        graphics="selkies",
                        network="bridge",
                        selkies_port=port,
                        engine="docker",
                        allow_non_runnable=True,
                    )

    def test_selkies_requires_bridge_network(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = self._bundle(tmp)
            with self.assertRaisesRegex(
                Exception, "graphics selkies requires network bridge"
            ):
                build_run_plan(
                    bundle,
                    graphics="selkies",
                    engine="docker",
                    network="none",
                    allow_non_runnable=True,
                )

    def test_catalog_headless_run_preserves_universal_selkies_init(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = self._bundle(tmp)
            plan = build_run_plan(
                bundle,
                graphics="headless",
                engine="docker",
                allow_non_runnable=True,
            )
        self.assertEqual(plan["container"]["argv"][-1], plan["runtime"]["image"])
        self.assertIn("CAGE_LAUNCH_SCRIPT_B64", plan["container"]["environment"])
        self.assertNotIn("bash", plan["container"]["argv"][-3:])


class ProducerRuntimeQualificationTests(unittest.TestCase):
    def test_cfw_release_declares_selkies_session_contract(self):
        import yaml

        data = yaml.safe_load(
            (ROOT / "recipes/notepadplusplus.cage.yaml").read_text(encoding="utf-8")
        )
        artifact = json.loads(
            (
                ROOT / "core/chocolatey/assets/cfw-runtime-v1.0.7-wine-11.0.json"
            ).read_text(encoding="utf-8")
        )
        data["modules"][0].setdefault("install", {})["runtimeArtifact"] = artifact
        graph = build_execution_graph(Manifest.from_dict(data))
        self.assertEqual(
            graph["runnerRuntime"]["sessionContract"], "cage.selkies-wayland/v1"
        )

    def test_cfw_rejects_parallel_selkies_image_field(self):
        import yaml

        data = yaml.safe_load(
            (ROOT / "recipes/notepadplusplus.cage.yaml").read_text(encoding="utf-8")
        )
        artifact = json.loads(
            (
                ROOT / "core/chocolatey/assets/cfw-runtime-v1.0.7-wine-11.0.json"
            ).read_text(encoding="utf-8")
        )
        artifact["selkiesImage"] = (
            "ghcr.io/pelagians/cage-wine-selkies@sha256:" + "e" * 64
        )
        data["modules"][0].setdefault("install", {})["runtimeArtifact"] = artifact
        with self.assertRaisesRegex(
            ManifestError, "unknown Chocolatey runtimeArtifact field"
        ):
            Manifest.from_dict(data)

    def test_unqualified_cfw_runtime_fails_closed_before_launch(self):
        import yaml

        data = yaml.safe_load(
            (ROOT / "recipes/notepadplusplus.cage.yaml").read_text(encoding="utf-8")
        )
        artifact = json.loads(
            (
                ROOT / "core/chocolatey/assets/cfw-runtime-v1.0.7-wine-11.0.json"
            ).read_text(encoding="utf-8")
        )
        artifact.pop("sessionContract")
        data["modules"][0].setdefault("install", {})["runtimeArtifact"] = artifact
        manifest = Manifest.from_dict(data)
        with tempfile.TemporaryDirectory() as tmp:
            bundle = create_bundle(manifest, Path(tmp), dry_run=True)
            for graphics in ("headless", "selkies"):
                with (
                    self.subTest(graphics=graphics),
                    self.assertRaisesRegex(Exception, "universal Selkies"),
                ):
                    build_run_plan(
                        bundle,
                        graphics=graphics,
                        engine="docker",
                        allow_non_runnable=True,
                    )


class SelkiesImageContractTests(unittest.TestCase):
    def test_all_catalog_runtime_images_use_one_selkies_image_contract(self):
        expected_base = (
            "ghcr.io/pelagians/pelagian-shell@sha256:"
            "5ad8e46d11bac94a5f7202c0f4cee5872f2f731b8602bac42329d42717d65122"
        )
        bases = set()
        for rel in (
            "container/runtimes/wine/Dockerfile",
            "container/runtimes/wine/Dockerfile",
            "container/runtimes/umu-proton-ge/Dockerfile",
        ):
            with self.subTest(rel=rel):
                text = (ROOT / rel).read_text(encoding="utf-8")
                match = re.search(
                    r"^FROM (ghcr\.io/pelagians/pelagian-shell@sha256:[0-9a-f]{64})$",
                    text,
                    re.MULTILINE,
                )
                self.assertIsNotNone(match)
                assert match is not None
                bases.add(match.group(1))
                self.assertIn("COPY container/selkies/root/ /", text)
                self.assertIn(
                    f'io.pelagians.cage.pelagian-shell-image="{expected_base}"',
                    text,
                )
                self.assertIn("pelagian-shellctl status", text)
                self.assertIn("pelagian-layoutd status", text)
                self.assertNotIn("SELKIES_BASE_IMAGE", text)
                self.assertNotIn("baseimage-selkies", text)
                self.assertNotIn("EXPOSE 3001", text)
                for inherited_default in (
                    "START_DOCKER",
                    "PIXELFLUX_WAYLAND",
                    "RESTART_APP",
                    "PATH=/lsiopy/bin",
                ):
                    self.assertNotIn(inherited_default, text)
                self.assertNotIn("xvfb", text.lower())
                self.assertNotIn("ENTRYPOINT", text)

        self.assertEqual(bases, {expected_base})

        self.assertFalse((ROOT / "container/desktop").exists())

    def test_catalog_has_one_universal_image_matrix_for_every_provider(self):
        from runtime.catalog import ci_matrix

        rows = ci_matrix()["include"]
        self.assertEqual(len(rows), 9)
        self.assertEqual(
            {row["provider"] for row in rows}, {"wine", "staging", "umu-proton-ge"}
        )
        self.assertTrue(all("desktop_dockerfile" not in row for row in rows))
        self.assertTrue(all(Path(row["dockerfile"]).is_file() for row in rows))

    def test_umu_image_enables_i386_before_apt_resolution(self):
        text = (ROOT / "container/runtimes/umu-proton-ge/Dockerfile").read_text(
            encoding="utf-8"
        )
        add_arch = text.index("dpkg --add-architecture i386")
        apt_update = text.index("apt-get update")
        self.assertLess(add_arch, apt_update)

    def test_umu_image_accepts_both_proven_ge_proton_driver_layouts(self):
        text = (ROOT / "container/runtimes/umu-proton-ge/Dockerfile").read_text(
            encoding="utf-8"
        )
        self.assertIn("files/lib64/wine/x86_64-unix/winex11.so", text)
        self.assertIn("files/lib/wine/x86_64-unix/winex11.so", text)

    def test_umu_selkies_image_pins_ge_proton_and_umu_release_assets(self):
        text = (ROOT / "container/runtimes/umu-proton-ge/Dockerfile").read_text(
            encoding="utf-8"
        )
        self.assertNotIn("unverified", text)
        self.assertNotIn("git+https://", text)
        self.assertIn(
            "python3-umu-launcher_${UMU_LAUNCHER_VERSION}-1_amd64_debian-13.deb", text
        )
        self.assertIn(
            "3de80fdcffdc5daabd65e7c9567aff4b8beeecc238eae11529fe737c0b4083f7", text
        )
        for digest in (
            "ce6dd663ea01725a31805ed5c165723a253cdf0945a6642907330742ae2de5e4",
            "51c580b66a833c73998fe00f0717eeac57197654040a2f2ed5189e3ee68d773d",
            "86a2b2962a2509104201b3532bc829d058d666bc8220417f71bd4af660b6d05781e9f684b3982339d695a5fd4babe19e97ec42a82a78311faf99fc1257280623",
        ):
            self.assertIn(digest, text)

    def test_selkies_overlay_uses_shell_consumer_hook_and_cage_s6_services(self):
        autostart = ROOT / "container/selkies/root/usr/local/bin/pelagian-shell-consumer"
        init = ROOT / "container/selkies/root/custom-cont-init.d/10-cage-session"
        labwc = ROOT / "container/selkies/root/defaults/labwc.xml"
        self.assertTrue(autostart.is_file())
        self.assertTrue(init.is_file())
        self.assertFalse(labwc.exists())
        init_text = init.read_text(encoding="utf-8")
        self.assertNotIn("autostart", init_text)
        for rel in (
            "container/runtimes/wine/Dockerfile",
            "container/runtimes/wine/Dockerfile",
            "container/runtimes/umu-proton-ge/Dockerfile",
        ):
            dockerfile_text = (ROOT / rel).read_text(encoding="utf-8")
            self.assertIn("/usr/local/bin/pelagian-shell-consumer", dockerfile_text)
            self.assertNotIn("/defaults/autostart", dockerfile_text)
            self.assertNotIn("autostart_wayland", dockerfile_text)
        selector = (
            ROOT / "container/selkies/root/usr/local/libexec/cage-select-wine-graphics"
        )
        self.assertTrue(selector.is_file())
        self.assertIn("Software\\Wine\\Drivers", selector.read_text(encoding="utf-8"))
        self.assertIn("Graphics", selector.read_text(encoding="utf-8"))
        self.assertIn("CAGE_LAUNCH_SCRIPT_B64", autostart.read_text(encoding="utf-8"))

    def test_runtime_environment_does_not_override_shell_owned_defaults(self):
        for rel in ("builder/executor.py", "runtime/launcher.py"):
            with self.subTest(rel=rel):
                text = (ROOT / rel).read_text(encoding="utf-8")
                for inherited_default in (
                    '"START_DOCKER"',
                    '"PIXELFLUX_WAYLAND"',
                    '"RESTART_APP"',
                ):
                    self.assertNotIn(inherited_default, text)

        workflow = (ROOT / ".github/workflows/containers.yml").read_text(
            encoding="utf-8"
        )
        for inherited_default in (
            "-e START_DOCKER=",
            "-e PIXELFLUX_WAYLAND=",
            "-e RESTART_APP=",
        ):
            self.assertNotIn(inherited_default, workflow)

    def test_docs_describe_pelagian_shell_as_the_runtime_owner(self):
        architecture = (ROOT / "docs/container-architecture.md").read_text(
            encoding="utf-8"
        )
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("immutable Pelagian Shell", architecture)
        self.assertIn("/usr/local/bin/pelagian-shell-consumer", architecture)
        self.assertNotIn("still derive directly from LinuxServer Selkies", architecture)
        self.assertIn("Pelagian Shell", readme)

    def test_labwc_shell_reexec_preserves_inner_session_environment(self):
        source = (ROOT / "container/selkies/root/usr/local/bin/pelagian-shell-consumer").read_text(
            encoding="utf-8"
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            autostart = root / "autostart"
            launch = root / "cage-launch.sh"
            marker = root / "launched"
            outer_marker = root / "outer"
            with_contenv = root / "with-contenv"
            with_contenv.write_text(
                "#!/bin/bash\n"
                "export DISPLAY=:1 WAYLAND_DISPLAY=wayland-1 "
                "XDG_RUNTIME_DIR=/config/.XDG\n"
                "printf '%s|%s|%s' \"$DISPLAY\" \"$WAYLAND_DISPLAY\" "
                "\"$XDG_RUNTIME_DIR\" > \"$TEST_OUTER_MARKER\"\n"
                "export CAGE_LAUNCH_SCRIPT_B64=\"$TEST_CAGE_LAUNCH_SCRIPT_B64\"\n"
                "exec \"$@\"\n",
                encoding="utf-8",
            )
            with_contenv.chmod(0o755)
            autostart.write_text(
                source.replace("/usr/bin/with-contenv", str(with_contenv))
                .replace("/usr/local/bin/pelagian-shell-consumer", str(autostart))
                .replace("/tmp/cage-launch.sh", str(launch)),
                encoding="utf-8",
            )
            encoded = base64.b64encode(
                (
                    f"printf '%s|%s|%s' \"$DISPLAY\" \"$WAYLAND_DISPLAY\" "
                    f"\"$XDG_RUNTIME_DIR\" > {marker}\n"
                ).encode()
            ).decode("ascii")
            environment = dict(os.environ)
            environment.pop("CAGE_LAUNCH_SCRIPT_B64", None)
            environment.pop("CAGE_CONTENV_LOADED", None)
            environment.update(
                {
                    "DISPLAY": ":0",
                    "WAYLAND_DISPLAY": "wayland-0",
                    "XDG_RUNTIME_DIR": "/config/.XDG",
                    "TEST_CAGE_LAUNCH_SCRIPT_B64": encoded,
                    "TEST_OUTER_MARKER": str(outer_marker),
                }
            )

            result = subprocess.run(
                ["sh", str(autostart)],
                capture_output=True,
                text=True,
                timeout=5,
                env=environment,
                check=False,
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(
                outer_marker.read_text(encoding="utf-8"),
                ":1|wayland-1|/config/.XDG",
            )
            self.assertEqual(
                marker.read_text(encoding="utf-8"),
                ":0|wayland-0|/config/.XDG",
            )

    def test_container_ci_smokes_actual_labwc_environment_import(self):
        workflows = ROOT / ".github/workflows"
        for filename in ("containers.yml", "oci-verification.yml"):
            self.assertIn("uses: ./.github/actions/oci-smoke", (workflows / filename).read_text())
        self.assertIn("load: true", (workflows / "oci-verification.yml").read_text())
        probe = (ROOT / ".github/actions/oci-smoke/action.yml").read_text()
        self.assertIn("Smoke actual Labwc environment import", probe)
        self.assertIn("CAGE_LABWC_SESSION_SENTINEL=actual-s6-environment", probe)
        self.assertIn("labwc-environment-imported", probe)

    def test_build_execution_is_a_native_s6_task_not_labwc_autostart(self):
        autostart = (ROOT / "container/selkies/root/usr/local/bin/pelagian-shell-consumer").read_text(
            encoding="utf-8"
        )
        task = ROOT / "container/selkies/root/etc/s6-overlay/s6-rc.d/svc-cage-task/run"
        registration = (
            ROOT
            / "container/selkies/root/etc/s6-overlay/s6-rc.d/user/contents.d/svc-cage-task"
        )
        self.assertNotIn("CAGE_BUILD_SCRIPT_B64", autostart)
        self.assertTrue(task.is_file())
        task_text = task.read_text(encoding="utf-8")
        self.assertIn("CAGE_BUILD_SCRIPT_B64", task_text)
        self.assertIn("wayland-1", task_text)
        self.assertIn("s6-setuidgid abc", task_text)
        self.assertIn("/run/cage-task/build.sh", task_text)
        self.assertNotIn("/tmp/cage-build.sh", task_text)
        self.assertIn("install -d -o root -g root -m 0755 /run/cage-task", task_text)
        self.assertIn("container-exit-code", task_text)
        init_text = (
            ROOT / "container/selkies/root/custom-cont-init.d/10-cage-session"
        ).read_text(encoding="utf-8")
        self.assertIn("/opt/cage/logs", init_text)
        self.assertNotIn("s6-setuidgid abc bash -c", task_text)
        self.assertIn("kill -TERM 1", task_text)
        self.assertTrue(registration.is_file())

    def test_universal_image_exposes_requalification_identity(self):
        text = (ROOT / "container/runtimes/wine/Dockerfile").read_text(encoding="utf-8")
        self.assertIn("org.pelagian.cage.session-contract=", text)
        self.assertIn("cage.selkies-wayland/v1", text)

    def test_abc_requests_root_supervisor_shutdown_through_state_receipt(self):
        autostart = (ROOT / "container/selkies/root/usr/local/bin/pelagian-shell-consumer").read_text(
            encoding="utf-8"
        )
        watcher = (
            ROOT / "container/selkies/root/etc/s6-overlay/s6-rc.d/svc-cage-shutdown/run"
        )
        registration = (
            ROOT
            / "container/selkies/root/etc/s6-overlay/s6-rc.d/user/contents.d/svc-cage-shutdown"
        )
        self.assertIn("shutdown-request", autostart)
        self.assertTrue(watcher.is_file())
        self.assertIn("kill -TERM 1", watcher.read_text(encoding="utf-8"))
        self.assertTrue(registration.is_file())
        self.assertNotIn("kill -TERM 1", autostart)

    def test_init_does_not_chown_the_caller_bundle_mount(self):
        init = (
            ROOT / "container/selkies/root/custom-cont-init.d/10-cage-session"
        ).read_text(encoding="utf-8")
        self.assertNotRegex(init, r"(?m)^\s*/opt/cage(?:\s|\\|$)")


class SelkiesOCIContractTests(unittest.TestCase):
    def test_application_image_inherits_s6_entrypoint(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = create_bundle(Manifest.from_dict(APP), Path(tmp), dry_run=True)
            materialize_runnable_prefix(bundle, entrypoint=APP["launch"]["entrypoint"])
            plan = create_oci_export_plan(bundle, tag="cage-demo:1", graphics="selkies")
        content = plan["containerfile"]["content"]
        self.assertNotIn("ENTRYPOINT", content)
        self.assertIn("FROM ghcr.io/pelagians/cage-wine:11.0", content)
        self.assertIn("CAGE_APP_LAUNCHER=/usr/local/bin/cage-app-launch", content)
        self.assertIn("CAGE_SESSION_MODE=selkies", content)

    def test_headless_application_image_also_inherits_s6_entrypoint(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = create_bundle(Manifest.from_dict(APP), Path(tmp), dry_run=True)
            materialize_runnable_prefix(bundle, entrypoint=APP["launch"]["entrypoint"])
            plan = create_oci_export_plan(
                bundle, tag="cage-demo:headless", graphics="headless"
            )
        content = plan["containerfile"]["content"]
        self.assertNotIn("ENTRYPOINT", content)
        self.assertNotIn("CMD [", content)
        self.assertIn("CAGE_APP_LAUNCHER=/usr/local/bin/cage-app-launch", content)
        self.assertIn("CAGE_EXIT_WHEN_DONE=true", content)


class SelkiesKubernetesContractTests(unittest.TestCase):
    def test_headless_export_preserves_universal_selkies_init(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = create_bundle(Manifest.from_dict(APP), Path(tmp), dry_run=True)
            plan = create_kube_export_plan(
                bundle,
                image="ghcr.io/pelagians/cage-app@sha256:" + "a" * 64,
                graphics="headless",
            )
        deployment = next(
            item for item in plan["resources"] if item["kind"] == "Deployment"
        )
        container = deployment["spec"]["template"]["spec"]["containers"][0]
        self.assertEqual(container["command"], ["/init"])
        self.assertEqual(container["securityContext"]["runAsUser"], 0)
        self.assertTrue(
            any(
                v["name"] == "cage-config"
                for v in deployment["spec"]["template"]["spec"]["volumes"]
            )
        )

    def test_selkies_export_rejects_unverified_wrong_mode_and_multiple_replicas(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = create_bundle(Manifest.from_dict(APP), Path(tmp), dry_run=True)
            image = "ghcr.io/acme/cage-app@sha256:" + "a" * 64
            with self.assertRaisesRegex(Exception, "verify receipt"):
                create_kube_export_plan(bundle, image=image, graphics="selkies")
            with self.assertRaisesRegex(Exception, "incomplete or failed"):
                create_kube_export_plan(
                    bundle,
                    image=image,
                    graphics="selkies",
                    image_verification={
                        "valid": True,
                        "imageRef": image,
                        "artifactMetadata": {"imageGraphics": "selkies"},
                    },
                )
            with self.assertRaisesRegex(Exception, "not a Selkies"):
                create_kube_export_plan(
                    bundle,
                    image=image,
                    graphics="selkies",
                    image_verification=_selkies_receipt(image, mode="headless"),
                )
            with self.assertRaisesRegex(Exception, "exactly one replica"):
                create_kube_export_plan(
                    bundle,
                    image=image,
                    graphics="selkies",
                    replicas=2,
                    image_verification=_selkies_receipt(image, mode="selkies"),
                )

    def test_selkies_export_adds_https_service_and_minimum_init_capabilities(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = create_bundle(Manifest.from_dict(APP), Path(tmp), dry_run=True)
            image = "ghcr.io/acme/cage-app@sha256:" + "a" * 64
            plan = create_kube_export_plan(
                bundle,
                image=image,
                graphics="selkies",
                image_verification=_selkies_receipt(image, mode="selkies"),
            )
        service = next(r for r in plan["resources"] if r["kind"] == "Service")
        ingress = next(
            r
            for r in plan["resources"]
            if r["kind"] == "NetworkPolicy"
            and r["metadata"]["name"].endswith("deny-ingress")
        )
        self.assertEqual(ingress["spec"]["ingress"], [])
        deployment = next(r for r in plan["resources"] if r["kind"] == "Deployment")
        self.assertEqual(
            service["spec"]["ports"],
            [{"name": "https", "port": 3001, "targetPort": 3001}],
        )
        container = deployment["spec"]["template"]["spec"]["containers"][0]
        self.assertEqual(
            container["ports"],
            [{"name": "https", "containerPort": 3001, "protocol": "TCP"}],
        )
        security = container["securityContext"]
        self.assertFalse(security["allowPrivilegeEscalation"])
        self.assertFalse(security["privileged"])
        self.assertEqual(
            security["capabilities"],
            {"drop": ["ALL"], "add": ["CHOWN", "SETGID", "SETUID"]},
        )
        self.assertEqual(container["command"], ["/init"])


if __name__ == "__main__":
    unittest.main()
