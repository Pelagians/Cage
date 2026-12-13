"""A failure-only diagnostic cannot become release qualification."""
import pytest
from artifact import releases


def test_first_launch_observation_cannot_qualify_release():
    with pytest.raises(releases.ReleaseError,match='successful application qualification'):
        releases.verify_evidence({'format':'appimage','architecture':'aarch64'},
            {'schemaVersion':'cage.appimage-first-launch-diagnostic/v1',
             'status':'observed','diagnosticOnly':True,'freshInstall':True,
             'exitCode':0,'wineStopped':True,'documentsPreserved':True})
