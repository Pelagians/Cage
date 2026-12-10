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
    {
        "family": "soda",
        "version": "11.0-10",
        "image": "ghcr.io/pelagians/cage-wine@sha256:342658ffc33dc9bb61f0b9e65912c6dce1b63903300c3e50f82c0306b3335541",
        "configId": "sha256:d772a14ed089eeebeeb6d9d2a1b609bdd0488b98643ba81c08dcb8f4b9f38528",
        "candidateId": "72fedf6228dd958e6c66c4156af28408151270b37b385dddb5d002c6cf5fccce",
        "sourceRevision": "75ceacbc281484a46704131ed3c338fbd08d3d3c",
        "runnerFilesSha256": "ccf99a5193754ac36dff0349fe7af18e8e84acf33fa826ce6417381aed1772a4",
    },
    {
        "family": "soda-experimental",
        "version": "11.0-39",
        "image": "ghcr.io/pelagians/cage-wine@sha256:f63db8e86ed843653146eade02d764c30af125ef98eea473685763acaeb4b37f",
        "configId": "sha256:449256499284be67fbf0c084fed0e8c5efb2049c093a089b35364abd2bd5c5d4",
        "candidateId": "1af6d193d57821792752f47020f177beaed0fd97bcda419b51dbf0c65f5cf68c",
        "sourceRevision": "dcb4e370d61aa17887903fcf61cad1a9859dd09d",
        "runnerFilesSha256": "94104bcba649cd2bc731fc5ffe0549d84a54c6370b6016ebb5e1800bb5ca47f8",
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
