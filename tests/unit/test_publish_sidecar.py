from __future__ import annotations

from pathlib import Path

from backend.app.application.media_metadata import read_publish_sidecar_metadata
from backend.app.infrastructure.publish_media import find_local_poster


def test_read_publish_sidecar_metadata_prefers_matching_nfo(tmp_path: Path) -> None:
    root = tmp_path / "movie"
    root.mkdir()
    video = root / "Journey.to.the.West.2017.1080p.mkv"
    nfo = root / "Journey.to.the.West.2017.1080p.nfo"
    video.write_bytes(b"x" * 1024)
    nfo.write_text(
        "\n".join(
            [
                "Journey.to.the.West.The.Demons.Strike.Back.2017.BluRay",
                "IMDB.......: https://www.imdb.com/title/tt5273624/",
                "RELEASE DATE: 2017-01-28",
            ]
        ),
        encoding="utf-8",
    )
    manifest = [("Journey.to.the.West.2017.1080p.mkv", 1024), (nfo.name, 120)]

    sidecar = read_publish_sidecar_metadata(root, manifest)
    assert [(item.namespace, item.value) for item in sidecar.external_ids] == [
        ("imdb", "tt5273624")
    ]
    assert sidecar.year == "2017"


def test_read_publish_sidecar_metadata_skips_episode_nfos_in_pack(tmp_path: Path) -> None:
    root = tmp_path / "show"
    (root / "Season 1").mkdir(parents=True)
    (root / "Season 1" / "Show.S01E01.mkv").write_bytes(b"a" * 100)
    (root / "Season 1" / "Show.S01E01.nfo").write_text(
        "<episodedetails><title>第一集</title><imdbid>tt9999999</imdbid></episodedetails>",
        encoding="utf-8",
    )
    (root / "Season 1" / "Show.S01E02.mkv").write_bytes(b"b" * 100)
    manifest = [
        ("Season 1/Show.S01E01.mkv", 100),
        ("Season 1/Show.S01E02.mkv", 100),
        ("Season 1/Show.S01E01.nfo", 80),
    ]
    sidecar = read_publish_sidecar_metadata(root, manifest)
    assert sidecar.titles == ()
    assert sidecar.external_ids == ()


def test_find_local_poster_picks_root_cover_for_single_movie(tmp_path: Path) -> None:
    root = tmp_path / "movie"
    root.mkdir()
    (root / "Movie.2024.1080p.mkv").write_bytes(b"x" * 1024)
    (root / "cover.jpg").write_bytes(b"\xff\xd8cover")
    manifest = [
        ("Movie.2024.1080p.mkv", 1024),
        ("cover.jpg", 7),
    ]
    poster = find_local_poster(root, manifest)
    assert poster is not None
    assert poster.name == "cover.jpg"


def test_find_local_poster_skips_nested_covers_in_collection(tmp_path: Path) -> None:
    root = tmp_path / "collection"
    (root / "Movie A").mkdir(parents=True)
    (root / "Movie B").mkdir(parents=True)
    for name in ("Movie A", "Movie B"):
        (root / name / "movie.mkv").write_bytes(b"x" * 1024)
        (root / name / "cover.jpg").write_bytes(b"\xff\xd8cover")
    manifest = [
        ("Movie A/movie.mkv", 1024),
        ("Movie A/cover.jpg", 7),
        ("Movie B/movie.mkv", 1024),
        ("Movie B/cover.jpg", 7),
    ]
    assert find_local_poster(root, manifest) is None
