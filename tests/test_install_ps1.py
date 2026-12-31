from pathlib import Path


def test_windows_installer_can_be_piped_to_iex():
    text = (Path(__file__).parents[1] / "deploy" / "install.ps1").read_bytes()
    assert text.isascii()
