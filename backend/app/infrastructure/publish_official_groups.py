"""官方制作组与所属站点映射（移植自 PTNexus sites_data.json 的 group 字段）。

转种声明需要说明原制作组归属的官种站，例如 OurTV 是 OurBits 官方组，
对应声明应为 ``[quote][b][color=blue]OurBits官组作品，感谢原制作者发布。[/color][/b][/quote]``。
这里只做静态映射，不依赖站点数据库字段，作为声明生成与后续禁转判断的兜底。
"""

from __future__ import annotations

_OFFICIAL_GROUP_TO_SITE: dict[str, str] = {
    "FRDS": "FRDS",
    "PTHome": "PTHome",
    "PTH": "PTHome",
    "PTHtv": "PTHome",
    "MWeb": "MTeam",
    "MTeam": "MTeam",
    "PTTV": "MTeam",
    "HDSky": "HDSky",
    "HDSWEB": "HDSky",
    "HDS": "HDSky",
    "HDSTV": "HDSky",
    "HDSPad": "HDSky",
    "TJTPU": "TJTPU",
    "PTerWEB": "PTerClub",
    "PTer": "PTerClub",
    "PTerDIY": "PTerClub",
    "PTerTV": "PTerClub",
    "PTerGame": "PTerClub",
    "PTerMV": "PTerClub",
    "HDHome": "HDHome",
    "HDH": "HDHome",
    "HDHTV": "HDHome",
    "HDHPad": "HDHome",
    "HDHWEB": "HDHome",
    "SHMA": "HDHome",
    "BtsHD": "BTSCHOOL",
    "BTSCHOOL": "BTSCHOOL",
    "BtsTV": "BTSCHOOL",
    "OurBits": "OurBits",
    "OurTV": "OurBits",
    "BMDru": "TCCF",
    "WiKi": "TTG",
    "TTG": "TTG",
    "NGB": "TTG",
    "NoVA": "hdcity",
    "52pt": "52pt",
    "CMCT": "CMCT",
    "CMCTV": "CMCT",
    "CMCTA": "CMCT",
    "￡CMCT": "CMCT",
    "Oldboys": "CMCT",
    "CHDBits": "CHDBits",
    "CHDWEB": "CHDBits",
    "CHD": "CHDBits",
    "FFansDIY": "PTsbao",
    "FFans": "PTsbao",
    "OPS": "PTsbao",
    "FHDMv": "PTsbao",
    "FFansAIeNcE": "PTsbao",
    "FFansBD": "PTsbao",
    "至尊宝": "PTsbao",
    "HDArea": "HDArea",
    "EPiC": "HDArea",
    "HDATV": "HDArea",
    "HDApad": "HDArea",
    "HDtime": "HDTime",
    "HDTime": "HDTime",
    "beAst": "HD4FANS",
    "OpenCD": "OpenCD",
    "JoyHD": "JoyHD",
    "U2": "U2",
    "HDU": "HDU",
    "discfan": "DiscFan",
    "DiscFan": "DiscFan",
    "BYRHD": "BYR",
    "HAIDAN": "HAIDAN",
    "HaiDanWEB": "HAIDAN",
    "HDFans": "HDFans",
    "DragonHD": "龙之家",
    "DragonHDWEB": "龙之家",
    "BCWEB": "hitpt",
    "ADE": "Audiences",
    "Audies": "Audiences",
    "ADWeb": "Audiences",
    "ADEbook": "Audiences",
    "ADAudio": "Audiences",
    "PigoWeb": "PigGo",
    "PigoHD": "PigGo",
    "SakuraWEB": "WinterSakura",
    "WScode": "WinterSakura",
    "HHWEB": "HHClub",
    "FFweb": "pt0ffcc",
    "RL": "红叶",
    "RLWEB": "红叶",
    "ZWEX": "ZHUQUE",
    "ZmWeb": "ZMPT",
    "ZmAudio": "ZMPT",
    "ZmPT": "ZMPT",
    "BUG": "cyanbug",
    "UBits": "UBits",
    "UBWEB": "UBits",
    "UBTV": "UBits",
    "AilMWeb": "Panda",
    "Panda": "Panda",
    "AilME": "Panda",
    "AilMTV": "Panda",
    "AilMUpscale": "Panda",
    "CarPT": "carpt",
    "YingWEB": "影",
    "AGSVWEB": "AGSV",
    "AGSVMUS": "AGSV",
    "AGSVPT": "AGSV",
    "AGSVMUSIC": "AGSV",
    "Eleph": "象岛",
    "ElephWeb": "象岛",
    "FROGE": "QingWa",
    "FROGWeb": "QingWa",
    "XingTan": "xingtan",
    "Kylin": "麒麟",
    "HDKWEB": "麒麟",
    "HDKylinWeb": "麒麟",
    "HDKTV": "麒麟",
    "Crab": "蟹黄堡",
    "QHstudIo": "HDDolby",
    "Dream": "HDDolby",
    "DBTV": "HDDolby",
    "CornerMV": "HDDolby",
    "DYZ-Movie": "LGS",
    "DYZ-WEB": "LGS",
    "DYZ-TV": "LGS",
    "DJWEB": "LGS",
    "LHD": "LemonHD",
    "LeagueWEB": "LemonHD",
    "NJTUPT": "njtupt",
    "Kufei": "kufei",
    "AFWEB": "ptlover",
    "HTPT": "htpt",
    "SewageWeb": "Sewage",
    "rainweb": "雨站",
    "rain": "雨站",
    "StarfallWeb": "星陨阁",
    "CSWEB": "财神",
    "CSPT": "财神",
    "HSWEB": "财神",
    "HSPT": "财神",
    "FnP": "fnp",
    "TangPT": "tmpt",
    "Tangweb": "tmpt",
    "13City": "13City",
    "LuckDIY": "LuckPT",
    "LuckAni": "LuckPT",
    "LuckWeb": "LuckPT",
    "LuckMusic": "LuckPT",
    "LuckDocu": "LuckPT",
    "HXWEB": "好学",
    "HX": "好学",
    "[PTS]": "ptskit",
    "CBGWT": "CBG",
    "EastWeb": "Tokyo",
    "VCB-Studio": "vcb",
    "BeiTai": "BeiTai",
    "jpopsuki": "Jpopsuki",
    "GodDramas": "playletpt",
    "3MWEB": "March",
    "LongPT": "LongPT",
    "LongWeb": "LongPT",
    "alingWEB": "aling",
    "cdfile": "CDFile",
    "UltraHD": "UltraHD",
    "AHDBits": "UltraHD",
    "UltraTV": "UltraHD",
    "52movieba": "52movie",
    "Tey": "tey",
    "Sunny": "Sunny",
    "NHDWeb": "NovaHD",
    "Dubhe": "dubhe",
    "DubheWeb": "dubhe",
    "Nature": "zrpt",
    "NatureWeb": "zrpt",
    "Moment": "momentpt",
    "HDVWEB": "HDvideo",
    "HDV": "HDvideo",
    "HDVTV": "HDvideo",
    "DStudio": "DStudio",
    "DS": "DStudio",
    "DepWeb": "DStudio",
    "COLAWEB": "ColaPT",
    "ZHENGLIFAN@Musopia": "Musopia",
}

_NORMALIZED_GROUP_TO_SITE: dict[str, str] = {
    key.strip().lower(): value for key, value in _OFFICIAL_GROUP_TO_SITE.items()
}

_TRANSFER_SOURCE_KINDS = frozenset({"SITE_TORRENT", "SEEDING_TORRENT"})
_DEFAULT_STATEMENT = "本资源由原制作者发布，感谢分享；转种请遵守来源站与目标站规则。"


def _release_group_candidates(team: str) -> list[str]:
    raw = team.strip()
    if not raw:
        return []
    candidates: list[str] = []

    def add(value: str) -> None:
        cleaned = value.strip().lstrip("-").strip()
        if cleaned and cleaned.lower() not in candidates:
            candidates.append(cleaned.lower())

    add(raw)
    if raw.lower().startswith("team."):
        add(raw[5:])
    if "@" in raw:
        for part in raw.split("@"):
            add(part)
    return candidates


def official_site_name_for_group(team: str) -> str:
    """根据发布名里的制作组（如 ``OurTV`` / ``-FRDS``）解析官组所属站点名称。"""
    for candidate in _release_group_candidates(team):
        matched = _NORMALIZED_GROUP_TO_SITE.get(candidate)
        if matched:
            return matched
    return ""


def default_publish_statement(source_kind: str, team: str, source_site_name: str = "") -> str:
    """返回草稿默认声明；转种按官组归属站点生成标准的蓝色引用声明。"""
    if source_kind not in _TRANSFER_SOURCE_KINDS:
        return _DEFAULT_STATEMENT
    official_site = official_site_name_for_group(team)
    if official_site:
        return (
            f"[quote][b][color=blue]{official_site}官组作品，感谢原制作者发布。[/color][/b][/quote]"
        )
    fallback_site = source_site_name.strip()
    if fallback_site:
        return f"[quote][b][color=blue]转自{fallback_site}，感谢原制作者发布。[/color][/b][/quote]"
    return _DEFAULT_STATEMENT
