"""Reviewed additional Mono runner definitions, addressable only by exact image."""

from foundations.cfw.identity import definitions


# Each entry explicitly names its supported provisioning template and observed
# loader inventory. A plain promotion cannot automatically add an entry here.
PROMOTED = (
    {
        "family": "wine",
        "version": "11.0",
        "image": "ghcr.io/pelagians/cage-wine@sha256:768cafe6424009b16dc1304db3f09e4f616966e7b803bc69a7ac1f561a0ddc9f",
        "configId": "sha256:ad8f7516d97a393a7bbfe86289db3c2713d502f0be80f37362560b9c38d76e48",
        "runnerFilesSha256": "ef8006f924195519f100b1cc757b9b3a82bfbea46fb8eb3363dce9c715e5b46c",
    },
    {
        "family": "wine-development",
        "version": "11.23",
        "image": "ghcr.io/pelagians/cage-wine@sha256:d63eafe6a221a748b2ee77a272b39dfb46a61ac489683ec4a232ee4e6eacfa9a",
        "configId": "sha256:4c95313cc0a970f1ca1b4c70f11eb5127edbaea6b957c5e80b82dc1374e8f71a",
        "candidateId": "de55b86ee5f1314f618789482dcd61f1a96c7d8e0cd135d266fefe554bd34142",
        "sourceRevision": "6a4bd25bb98dd0a840bef4a5ee8e8f4e07f3a987",
        "runnerFilesSha256": "b4ebc761d200c325e828ccc5decd0ebfd4f44374d9b2760560cb4b8b1433197a",
    },
)


def promoted_definitions():
    """Keep earlier exact definitions intact; never resolve a mutable alias here."""
    historical = {(row["target"]["family"], row["target"]["version"]): row for row in definitions()}
    return [
        {
            "target": {
                **historical[(entry["family"], entry["version"])]["target"],
                **{key: value for key, value in entry.items() if key != "runnerFilesSha256"},
            },
            "runnerFilesSha256": entry["runnerFilesSha256"],
        }
        for entry in PROMOTED
    ]
