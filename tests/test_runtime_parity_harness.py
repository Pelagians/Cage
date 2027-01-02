"""Producer-fixture safeguards; actual adapter execution is a separate x86 CI job."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from core.manifest import Manifest
from core.capabilities import compile_capabilities

ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('runtime_parity_harness',ROOT/'scripts/test-capability-runtimes.py')
harness=importlib.util.module_from_spec(spec);spec.loader.exec_module(harness)


class RuntimeParityHarnessTests(unittest.TestCase):
    def test_podman_uses_private_user_config_and_rejects_another_store(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, CONTAINERS_STORAGE_CONF='inherited'):
            with harness.qualification(Path(tmp)/'evidence') as work:
                home=harness.private_home(work)
                info={'host':{'security':{'rootless':True}},
                      'store':{'graphRoot':str(home/'podman/storage'),'runRoot':'wrong'}}
                with patch.object(subprocess,'check_output',return_value=json.dumps(info)) as call:
                    with self.assertRaisesRegex(RuntimeError,'private rootless store'):
                        with harness.private_podman():
                            self.fail('admitted another store')
                    call.assert_called_once()
                self.assertNotIn('CONTAINERS_STORAGE_CONF',os.environ)
                config=(home/'.config/containers/storage.conf').read_text()
                for key,leaf in [('graphroot','storage'),('runroot','run')]:
                    self.assertIn(key+'='+json.dumps(str(home/'podman'/leaf)),config.splitlines())

    def test_podman_removes_both_release_names_without_forcing_digest_removal(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ):
            with harness.qualification(Path(tmp)/'evidence') as work:
                root=harness.private_home(work)/'podman'
                info=json.dumps({'host':{'security':{'rootless':True}},
                                 'store':{'graphRoot':str(root/'storage'),'runRoot':str(root/'run')}})
                refs=['localhost/cage-runtime-parity:trial','localhost/sha256:'+'a'*64,'b'*64]
                replies=[info,'',info,'\n'.join(refs),info,'']
                with patch.object(subprocess,'check_output',side_effect=replies) as query, \
                        patch.object(subprocess,'run') as remove:
                    with harness.private_podman():
                        pass
                    listing=query.call_args_list[3].args[0]
                    self.assertIn('--no-trunc',listing)
                    self.assertIn('{{.Repository}}:{{.Tag}}',listing[-1])
                    self.assertIn('{{.ID}}',listing[-1])
                    remove.assert_called_once_with(['podman','--remote=false','image','rm','--ignore',*refs],
                                                   check=True,timeout=180)
                    self.assertEqual(query.call_count,len(replies))

    def test_real_fixture_declares_one_contract_for_all_formats(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);(root/'inputs').mkdir();(root/'inputs/probe.zip').write_bytes(b'fixture')
            paths={name:root/(name+' café') for name in ('read','write','replacement','denied','protected')}
            raw=harness.fixture_recipe('io.github.Pelagians.Cage.ParityFixture',root,paths)
            manifest=Manifest.from_dict(raw)
            plans=[compile_capabilities(manifest,kind) for kind in ('oci','flatpak','appimage')]
            self.assertEqual(len({p['contractDigest'] for p in plans}),1)
            for kind in ('oci','flatpak','appimage'):
                denied=compile_capabilities(manifest,kind,decisions={'network':'deny','devices':'deny'})
                self.assertTrue(denied['launchAllowed'])
                self.assertTrue(all(not item['grant'] for item in denied['requests'] if item['id'] in ('network','devices')))

    def test_state_reader_accepts_compact_v2_without_rewriting_it(self):
        from runtime.desktop_launch import prepare_generation, inventory_tree, plan_identity
        from tests.test_capability_delivery import plan
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);seed=root/'seed';(seed/'drive_c').mkdir(parents=True)
            p=plan();p['seedDigest']=harness.digest_json(inventory_tree(seed))
            state=root/'state';prefix,_=prepare_generation(seed,inventory_tree(seed),state,plan_identity(p),p,'launch')
            before=(state/'state.json').read_bytes()
            self.assertNotIn('generations',json.loads(before))
            record=harness._read_generations(state)
            self.assertEqual(state/record['active'],prefix)
            self.assertEqual(record['generations'][0]['identity'],plan_identity(p))
            self.assertEqual((state/'state.json').read_bytes(),before)

    def test_synthetic_fixture_refuses_preexisting_object(self):
        with tempfile.TemporaryDirectory() as temporary:
            fixture=harness.NullFixture('unit-test')
            fixture.path=Path(temporary)/'occupied';fixture.path.write_text('preserve')
            with patch.object(harness.subprocess,'run') as run:
                with self.assertRaisesRegex(RuntimeError,'already occupied'):fixture.create()
                run.assert_not_called()
            self.assertEqual(fixture.path.read_text(),'preserve')

    def test_linux_probe_file_transport_works_with_closed_stdout(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);read=root/'read';write=root/'write';read.mkdir();write.mkdir()
            (read/'canary').write_bytes(b'cage-probe-canary\n')
            output=root/'result.json';ready=root/'ready.json'
            args=[sys.executable,str(ROOT/'tests/probes/capability_probe.py'),'--read',str(read/'canary'),'--write',str(write),
                  '--denied',str(root/'denied'),'--protected',str(root/'protected'),'--output',str(output),
                  '--device','/dev/cage-parity-no-such-fixture','--hotplug-seconds','0','--ready',str(ready)]
            result=subprocess.run(args,preexec_fn=lambda:os.close(1),capture_output=True,text=True,timeout=15)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertEqual(json.loads(output.read_text())['status'],'observed')
            self.assertFalse(json.loads(ready.read_text())['initialDeviceAccessible'])
