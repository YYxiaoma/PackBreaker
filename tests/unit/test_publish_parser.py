# ruff: noqa: E501
from backend.app.infrastructure.publish_parser import parse_release_fields
from backend.app.infrastructure.publish_site_rules import _normalize_audio_codec

SAMPLE_MEDIA_INFO = """General
Unique ID                                : 123
Format                                   : MPEG-4
Overall bit rate                         : 36.3 Mb/s
Video
ID                                       : 1
Format                                   : HEVC
Format/Info                              : High Efficiency Video Coding
Format profile                           : Main 10@L5@High
HDR format                               : Dolby Vision, Version 1.0, dvhe.08.06, BL+RPU, HLG compatible
Width                                    : 3 840 pixels
Height                                   : 2 080 pixels
Bit depth                                : 10 bits
Frame rate                               : 60.000 FPS
Audio #1
ID                                       : 2
Format                                   : DTS
Format/Info                              : Digital Theater Systems
Channel(s)                               : 6 channels
Channel layout                           : L R C LFE Ls Rs
Language                                 : Chinese
Title                                    : 国语 DTS 5.1
Audio #2
ID                                       : 3
Format                                   : E-AC-3 JOC
Format/Info                              : Enhanced AC-3 with Joint Object Coding
Commercial name                          : Dolby Digital Plus with Dolby Atmos
Channel(s)                               : 6 channels
Language                                 : Chinese
Title                                    : 国语杜比全景声
Audio #3
Format                                   : AAC LC
Channel(s)                               : 2 channels
Language                                 : English
"""


def test_parse_release_fields_matches_ptnexus_style() -> None:
    fields = parse_release_fields(
        "[欢迎来龙餐馆].Once.Upon.a.Time.in.the.Middle.East.2026.60fps.2160p."
        "WEB-DL.H265.10bit.DV.DTS.5.1-OurTV",
        SAMPLE_MEDIA_INFO,
    )
    assert fields["main_title"] == "Once Upon a Time in the Middle East"
    assert fields["title"] == (
        "Once Upon a Time in the Middle East 2026 2160p 60fps WEB-DL DoVi H.265 10bit DTS 5.1-OurTV"
    )
    assert fields["year"] == "2026"
    assert fields["resolution"] == "2160p"
    assert fields["frame_rate"] == "60fps"
    assert fields["medium"] == "WEB-DL"
    assert fields["hdr"] == "DoVi"
    assert fields["video_codec"] == "H.265"
    assert fields["bit_depth"] == "10bit"
    assert fields["audio_codec"] == "DTS 5.1 3Audios"
    assert fields["team"] == "OurTV"
    assert fields["source"] == "WEB-DL"
    assert "高帧率" in fields["tags"]
    assert "高码率" in fields["tags"]
    assert "杜比视界" in fields["tags"]


def test_parse_release_fields_tv_and_release_group() -> None:
    fields = parse_release_fields("Show.S01E02.2024.2160p.WEB-DL.DDP5.1.Atmos.H265-GROUP", "")
    assert fields["category"] == "tv"
    assert fields["season_episode"] == "S01E02"
    assert fields["main_title"] == "Show"
    assert fields["audio_codec"] == "DDP 5.1 Atmos"
    assert fields["video_codec"] == "H.265"
    assert fields["team"] == "GROUP"


def test_audio_codec_fallback_accepts_rich_display() -> None:
    assert _normalize_audio_codec(None, "DTS 5.1 7Audios") == "audio.dts"
    assert _normalize_audio_codec(None, "DDP 5.1 Atmos") == "audio.ddp_atmos"
    assert _normalize_audio_codec(None, "DTS-HD MA 5.1") == "audio.dts_hd_ma"
