import os
from pathlib import Path

from deck.core import config
from deck.features import logins


def test_tests_never_see_the_real_home_or_logins(real_home):
    assert real_home not in (Path.home(), config.HOME)
    for path in (Path.home(), config.HOME, config.DATA, logins._gh_hosts_path(), logins._codex_auth_path(),
                 Path(os.environ["APPDATA"]), Path(os.environ["LOCALAPPDATA"])):
        assert "deck-tests-" in str(path), path
