from backend.app.infrastructure.publish_official_groups import (
    default_publish_statement,
    official_site_name_for_group,
)


def test_official_site_name_resolves_ourtv_to_ourbits() -> None:
    assert official_site_name_for_group("OurTV") == "OurBits"
    assert official_site_name_for_group("-OurTV") == "OurBits"
    assert official_site_name_for_group("team.OurTV") == "OurBits"
    assert official_site_name_for_group("OurTV@example") == "OurBits"


def test_transfer_statement_uses_blue_quote_bbcode() -> None:
    statement = default_publish_statement("SEEDING_TORRENT", "OurTV", "HDTime")
    assert statement == (
        "[quote][b][color=blue]OurBits官组作品，感谢原制作者发布。[/color][/b][/quote]"
    )


def test_transfer_statement_falls_back_to_source_site_when_group_unknown() -> None:
    statement = default_publish_statement("SITE_TORRENT", "UnknownGroup", "HDTime")
    assert statement == ("[quote][b][color=blue]转自HDTime，感谢原制作者发布。[/color][/b][/quote]")


def test_local_media_keeps_generic_statement() -> None:
    statement = default_publish_statement("LOCAL_MEDIA", "OurTV", "HDTime")
    assert statement == "本资源由原制作者发布，感谢分享；转种请遵守来源站与目标站规则。"
