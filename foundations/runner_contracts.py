"""Reviewed additional Mono runner definitions, addressable only by exact image."""

from foundations.identity import definitions
from runtime.catalog import published_repository


STABLE_MONO_IMAGE = published_repository("wine") + "@sha256:768cafe6424009b16dc1304db3f09e4f616966e7b803bc69a7ac1f561a0ddc9f"

# Each entry explicitly names its supported provisioning template and observed
# loader inventory. A plain promotion cannot automatically add an entry here.
PROMOTED = (
    {
        "family": "wine",
        "version": "11.0",
        "manifest": STABLE_MONO_IMAGE.split("@", 1)[1],
        "configId": "sha256:ad8f7516d97a393a7bbfe86289db3c2713d502f0be80f37362560b9c38d76e48",
        "runnerFilesSha256": "ef8006f924195519f100b1cc757b9b3a82bfbea46fb8eb3363dce9c715e5b46c",
    },
    {
        "family": "wine-development",
        "version": "11.23",
        "manifest": "sha256:d63eafe6a221a748b2ee77a272b39dfb46a61ac489683ec4a232ee4e6eacfa9a",
        "configId": "sha256:4c95313cc0a970f1ca1b4c70f11eb5127edbaea6b957c5e80b82dc1374e8f71a",
        "candidateId": "de55b86ee5f1314f618789482dcd61f1a96c7d8e0cd135d266fefe554bd34142",
        "sourceRevision": "6a4bd25bb98dd0a840bef4a5ee8e8f4e07f3a987",
        "runnerFilesSha256": "b4ebc761d200c325e828ccc5decd0ebfd4f44374d9b2760560cb4b8b1433197a",
    },
    {
        "family": "soda",
        "version": "11.0-10",
        "manifest": "sha256:342658ffc33dc9bb61f0b9e65912c6dce1b63903300c3e50f82c0306b3335541",
        "configId": "sha256:d772a14ed089eeebeeb6d9d2a1b609bdd0488b98643ba81c08dcb8f4b9f38528",
        "candidateId": "72fedf6228dd958e6c66c4156af28408151270b37b385dddb5d002c6cf5fccce",
        "sourceRevision": "75ceacbc281484a46704131ed3c338fbd08d3d3c",
        "runnerFilesSha256": "ccf99a5193754ac36dff0349fe7af18e8e84acf33fa826ce6417381aed1772a4",
    },
    {
        "family": "soda-experimental",
        "version": "11.0-39",
        "manifest": "sha256:f63db8e86ed843653146eade02d764c30af125ef98eea473685763acaeb4b37f",
        "configId": "sha256:449256499284be67fbf0c084fed0e8c5efb2049c093a089b35364abd2bd5c5d4",
        "candidateId": "1af6d193d57821792752f47020f177beaed0fd97bcda419b51dbf0c65f5cf68c",
        "sourceRevision": "dcb4e370d61aa17887903fcf61cad1a9859dd09d",
        "runnerFilesSha256": "94104bcba649cd2bc731fc5ffe0549d84a54c6370b6016ebb5e1800bb5ca47f8",
    },
    {
        "family": "wine-development",
        "version": "11.23",
        "manifest": "sha256:ac3b442dd8e73e1356448f9b3f80098cc9e1962aeb8e9ab27db719e1feed550a",
        "configId": "sha256:d5e57710af2e53731525672edc1755414ea1429ac1cfc1af20c4d66505a62244",
        "candidateId": "f8cee7593c0b966007d73ac84321fbc4994edd7466d2e23befeb525297452e20",
        "sourceRevision": "6a4bd25bb98dd0a840bef4a5ee8e8f4e07f3a987",
        "runnerFilesSha256": "b4ebc761d200c325e828ccc5decd0ebfd4f44374d9b2760560cb4b8b1433197a",
    },
    {
        "family": "soda",
        "version": "11.0-10",
        "manifest": "sha256:443ac5192d4911ff675d3fbcd3cde67b24fedc61d22cc1ace698b8fbc0072570",
        "configId": "sha256:0a0208f9dafd071230c47cd82be66ac8fdc68916c397248994b2131331328715",
        "candidateId": "faea87b2cc8a6b12b33a1b94b42249780dc3968d9c071182b0d9107e29f722e0",
        "sourceRevision": "75ceacbc281484a46704131ed3c338fbd08d3d3c",
        "runnerFilesSha256": "ccf99a5193754ac36dff0349fe7af18e8e84acf33fa826ce6417381aed1772a4",
    },
    {
        "family": "wine-development",
        "version": "11.23",
        "manifest": "sha256:1e9608f6ce0cc9e2f543427f17e504578e5d3b756d7e4fffd3f4ce6ab87fd4f6",
        "configId": "sha256:5624935bee072a50b10789ef4783ba212f5ed72bdc1d753128e412c9aaec87ea",
        "candidateId": "ea909fc1fcb68ac58e4607c09dde4289cd79687d36843d62692061bb8efff16a",
        "sourceRevision": "6a4bd25bb98dd0a840bef4a5ee8e8f4e07f3a987",
        "runnerFilesSha256": "b4ebc761d200c325e828ccc5decd0ebfd4f44374d9b2760560cb4b8b1433197a",
    },
    {
        "family": "soda",
        "version": "11.0-10",
        "manifest": "sha256:ddd1077e6a8d39923deac915eaaba007c651acfc537631b46c4820c050e0beda",
        "configId": "sha256:d36f89762907c1c89ff23554414de9e309121f05d9105a99f67f0d6568c7f952",
        "candidateId": "84442eb3e211c4dd61172b88af8e05fb396bbd4fbcc038da0bc58f8fe12801c3",
        "sourceRevision": "75ceacbc281484a46704131ed3c338fbd08d3d3c",
        "runnerFilesSha256": "ccf99a5193754ac36dff0349fe7af18e8e84acf33fa826ce6417381aed1772a4",
    },
)


def promoted_definitions():
    """Bind the recorded manifest identities to the current family repositories."""
    historical = {(row["target"]["family"], row["target"]["version"]): row for row in definitions()}
    return [
        {
            "target": {
                **historical[(entry["family"], entry["version"])]["target"],
                **{key: value for key, value in entry.items() if key not in ("manifest", "runnerFilesSha256")},
                "image": f"{published_repository(entry['family'])}@{entry['manifest']}",
            },
            "runnerFilesSha256": entry["runnerFilesSha256"],
        }
        for entry in PROMOTED
    ]
