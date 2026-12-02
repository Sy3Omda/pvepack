from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from pvepack.build.render import placeholders_in, render_file, render_text, render_tree
from pvepack.errors import BuildError


def test_placeholders_and_substitution() -> None:
    text = 'hello {{ NAME }} and {{PASSWORD}}'
    assert placeholders_in(text) == {'NAME', 'PASSWORD'}
    rendered = render_text(text, {'NAME': 'pvepack', 'PASSWORD': 's3cret'})
    assert rendered == 'hello pvepack and s3cret'


def test_missing_placeholder_raises() -> None:
    with pytest.raises(BuildError, match='missing placeholder values: PASSWORD'):
        render_text('<a>{{PASSWORD}}</a>', {'NAME': 'x'})


def test_xml_values_are_escaped() -> None:
    rendered = render_text('<Password>{{P}}</Password>', {'P': 'a&b<c>'}, xml=True)
    assert rendered == '<Password>a&amp;b&lt;c&gt;</Password>'


def test_render_file_is_private_and_escapes_xml(tmp_path: Path) -> None:
    source = tmp_path / 'Autounattend.xml'
    source.write_text('<Name>{{COMPUTER_NAME}}</Name>', encoding='utf-8')
    target = render_file(source, tmp_path / 'out' / 'Autounattend.xml', {'COMPUTER_NAME': 'a&b'})
    assert target.read_text() == '<Name>a&amp;b</Name>'
    assert target.stat().st_mode & 0o777 == 0o600


def test_render_tree_renders_nested_files(tmp_path: Path) -> None:
    root = tmp_path / 'templates'
    (root / 'scripts').mkdir(parents=True)
    (root / 'Autounattend.xml').write_text('<r>{{A}}</r>', encoding='utf-8')
    (root / 'scripts' / 'bootstrap.ps1').write_text('$v = "{{A}}"', encoding='utf-8')
    target = tmp_path / 'answer'
    rendered = render_tree(root, target, {'A': 'value'})
    assert len(rendered) == 2
    assert (target / 'Autounattend.xml').read_text() == '<r>value</r>'
    assert '$v = "value"' in (target / 'scripts' / 'bootstrap.ps1').read_text()


def test_empty_template_tree_is_an_error(tmp_path: Path) -> None:
    root = tmp_path / 'empty'
    root.mkdir()
    with pytest.raises(BuildError, match='empty'):
        render_tree(root, tmp_path / 'out', {})


def test_windows_answer_file_has_bootstrap_handoffs() -> None:
    """WinRM needs a specialize launcher and a direct first-logon fallback."""
    answer = (
        Path(__file__).resolve().parents[2]
        / 'packer'
        / 'os'
        / 'windows-11-ltsc2024'
        / 'Autounattend.xml'
    )
    root = ET.fromstring(answer.read_text(encoding='utf-8'))
    namespace = {'u': 'urn:schemas-microsoft-com:unattend'}

    launcher = root.find(
        ".//u:settings[@pass='specialize']/u:component[@name='Microsoft-Windows-Deployment']"
        "/u:RunSynchronous/u:RunSynchronousCommand/u:Path",
        namespace,
    )

    assert launcher is not None
    assert launcher.text == (
        r'cmd.exe /c "for %D in (D E F G H) do @if exist '
        r'%D:\bootstrap-specialize.cmd call %D:\bootstrap-specialize.cmd"'
    )

    first_logon = root.find(
        ".//u:settings[@pass='oobeSystem']/u:component[@name='Microsoft-Windows-Shell-Setup']"
        "/u:FirstLogonCommands/u:SynchronousCommand/u:CommandLine",
        namespace,
    )
    assert first_logon is not None
    assert first_logon.text == (
        "powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "
        "\"$volume=Get-Volume -FileSystemLabel 'OEMDRV' | Select-Object -First 1; "
        "if ($null -eq $volume) { exit 5 }; & ($volume.DriveLetter + ':\\bootstrap-firstlogon.ps1')\""
    )

    specialize_launcher = answer.with_name('bootstrap-specialize.cmd').read_text(encoding='utf-8')
    for staged_file in (
        'bootstrap-system.ps1',
        'sysprep-unattend.xml',
        'cloudbase-init.conf',
        'cloudbase-init-unattend.conf',
    ):
        assert staged_file in specialize_launcher
    # The MSI name comes from the catalog pin; stage it by wildcard so a
    # version bump needs no per-release edit.
    assert '*.msi' in specialize_launcher
    assert 'set "CDROOT=%~d0"' in specialize_launcher
    assert 'PreventDeviceEncryption' in answer.read_text(encoding='utf-8')
    assert '/SC MINUTE /MO 1 /RU SYSTEM' in specialize_launcher
    first_logon_script = answer.with_name('bootstrap-firstlogon.ps1').read_text(encoding='utf-8')
    assert "Registering SYSTEM bootstrap retry task" in first_logon_script
    assert "/SC MINUTE /MO 1 /RU SYSTEM" in first_logon_script
    assert "after QGA and WinRM are both ready" in first_logon_script
    assert root.find(".//u:settings[@pass='offlineServicing']", namespace) is not None
    bootstrap = answer.with_name('bootstrap-system.ps1').read_text(encoding='utf-8')
    assert "$script:LogPath = 'C:\\ProgramData\\pvepack\\bootstrap.log'" in bootstrap
    assert "New-Item -ItemType Directory -Path $script:LogPath" not in bootstrap
    assert "New-Item -ItemType Directory -Path $stateDirectory -Force" in bootstrap
    assert "Get-WSManInstance -ResourceURI 'winrm/config/Listener' -Enumerate" in bootstrap
    assert "Where-Object { $_.Transport -eq 'HTTPS' -and $_.Address -eq '*' }" in bootstrap
    assert 'LocalAccountTokenFilterPolicy' in bootstrap
    assert "-Value 1 -Force" in bootstrap
    seal = answer.with_name('seal-sysprep.ps1').read_text(encoding='utf-8')
    assert "{{BUILD_NETWORK_MODE}}" in bootstrap
    assert 'New-NetIPAddress' in bootstrap
    assert 'Set-NetIPInterface -InterfaceIndex $interfaceIndex -Dhcp Enabled' in seal
    assert 'Set-DnsClientServerAddress -InterfaceIndex $interfaceIndex -ResetServerAddresses' in seal
    assert "Remove-ItemProperty -LiteralPath $uacPolicyPath -Name 'LocalAccountTokenFilterPolicy'" in seal
    assert 'manage-bde.exe' in seal
    assert 'Get-BitLockerVolume' in seal
