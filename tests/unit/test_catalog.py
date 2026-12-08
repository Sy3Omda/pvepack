from __future__ import annotations

from pathlib import Path

from pvepack.catalog.loader import load_releases


def test_catalog_loads_all_releases() -> None:
    releases = load_releases(Path('catalog/releases'))
    assert {release.id for release in releases} == {
        'debian-13',
        'windows-10-ltsc2021',
        'windows-11-ltsc2024',
        'windows-server-2016',
        'windows-server-2019',
        'windows-server-2025',
    }
    server = next(release for release in releases if release.id == 'windows-server-2025')
    assert server.mode == 'installation_only'
    assert server.profiles == []
    assert server.hardware.image_index == 2
    assert server.media == ['win-server-2025-eval-en-us']


def test_linux_release_is_catalogued() -> None:
    releases = {release.id: release for release in load_releases(Path('catalog/releases'))}
    debian = releases['debian-13']
    assert debian.hardware.pve_os == 'l26'
    assert debian.media == ['debian-13.7-amd64-dvd-1']


def test_client_releases_are_customized() -> None:
    releases = {release.id: release for release in load_releases(Path('catalog/releases'))}
    assert releases['windows-11-ltsc2024'].mode == 'customized'
    assert releases['windows-10-ltsc2021'].mode == 'customized'


def test_media_catalog_has_server_and_linux_pins() -> None:
    from pvepack.media.loader import load_media

    pins = {pin.id: pin for pin in load_media(Path('catalog/media'))}
    assert {
        'debian-13.7-amd64-dvd-1',
        'win-server-2025-eval-en-us',
        'win10-ltsc2021-eval-en-us',
        'win11-ltsc2024-eval-en-us',
    } <= set(pins)
    server = pins['win-server-2025-eval-en-us']
    assert server.url.startswith('https://software-static.download.prss.microsoft.com/')
    debian = pins['debian-13.7-amd64-dvd-1']
    assert debian.url.startswith('https://gemmei.ftp.acc.umu.se/')


def test_new_release_and_media_are_data_only(tmp_path: Path) -> None:
    """A new pack is just a new release YAML + media YAML + overlay directory."""
    import shutil

    from pvepack.media.loader import load_media

    src_releases = Path('catalog/releases')
    src_media = Path('catalog/media')
    releases_dir = tmp_path / 'releases'
    media_dir = tmp_path / 'media'
    shutil.copytree(src_releases, releases_dir)
    shutil.copytree(src_media, media_dir)

    rel_text = (src_releases / 'windows-11-ltsc2024.yaml').read_text(encoding='utf-8')
    med_text = (src_media / 'win11-ltsc2024-eval-en-us.yaml').read_text(encoding='utf-8')
    (releases_dir / 'windows-11-lab.yaml').write_text(
        rel_text.replace('id: windows-11-ltsc2024', 'id: windows-11-lab').replace(
            'media: [win11-ltsc2024-eval-en-us]', 'media: [lab-media]'
        ),
        encoding='utf-8',
    )
    (media_dir / 'lab-media.yaml').write_text(
        med_text.replace('id: win11-ltsc2024-eval-en-us', 'id: lab-media').replace(
            'release: windows-11-ltsc2024', 'release: windows-11-lab'
        ),
        encoding='utf-8',
    )

    releases = load_releases(releases_dir)
    assert any(release.id == 'windows-11-lab' for release in releases)
    assert any(media.id == 'lab-media' for media in load_media(media_dir))
