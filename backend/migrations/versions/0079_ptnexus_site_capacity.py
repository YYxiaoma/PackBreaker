"""站点类型容量扩容：补入 PTNexus 80 站规范所需的 22 个站点类型。

Revision ID: 0079_ptnexus_site_capacity
Revises: 0078_publish
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0079_ptnexus_site_capacity"
down_revision: str | None = "0078_publish"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_SITE_KINDS = (
    "13CITY",
    "1PTBA",
    "52MOVIE",
    "52PT",
    "AGSVPT",
    "ALINGPT",
    "AUDIENCES",
    "BAOZI",
    "BEITAI",
    "BTSCHOOL",
    "BYRBT",
    "CARPT",
    "CBG",
    "CDY",
    "CHDBITS",
    "CNSCG",
    "COLAPT",
    "CRABPT",
    "CSPT",
    "CYANBUG",
    "DABAOJIAN",
    "DAJIAO",
    "DHTCLUB",
    "DISCFAN",
    "DRAGONHD",
    "DSTUDIO",
    "DUBHE",
    "ECUSTPT",
    "FHPT",
    "FILEPT",
    "FREEFARM",
    "GAINBOUND",
    "HAIDAN",
    "HARES",
    "HD4FANS",
    "HDAI",
    "HDAREA",
    "HDATMOS",
    "HDBAO",
    "HDCITY",
    "HDCLONE",
    "HDDISK",
    "HDDOLBY",
    "HDFANS",
    "HDHOME",
    "HDKYLIN",
    "HDPT",
    "HDSKY",
    "HDSTREET",
    "HDTIME",
    "HDUPT",
    "HDVIDEO",
    "HDZONE",
    "HHCLUB",
    "HITPT",
    "HSPT",
    "HUDBT",
    "HXPT",
    "ICC2022",
    "ILOLICON",
    "ITZMX",
    "JOYHD",
    "KEEPFRDS",
    "KUFEI",
    "KUNLUN",
    "LAJIDUI",
    "LEMONHD",
    "LEMONHDNET",
    "LEMONHDORG",
    "LINGYIN_CLUB",
    "LONGPT",
    "LUCKPT",
    "MARCH",
    "MOECAT",
    "MTEAM",
    "MUXUEGE",
    "MYPT",
    "NANYANGPT",
    "NOVAHD",
    "NPUPT",
    "NWSUAF6",
    "OSHEN",
    "OURBITS",
    "PANDAPT",
    "PT99",
    "PTCAFE",
    "PTCHINA",
    "PTDREAM",
    "PTERCLUB",
    "PTFANS",
    "PTGTK",
    "PTHOME",
    "PTLGS",
    "PTLOVER",
    "PTMSG",
    "PTSBAO",
    "PTSKIT",
    "PTTIME",
    "PTVICOMO",
    "PTZONE",
    "QINGWAPT",
    "QINGYINGPT",
    "RAILGUNPT",
    "RAINGFH",
    "RETROFLIX",
    "ROUSI_PRO",
    "RS",
    "SBPT",
    "SEWERPT",
    "SHARKPT",
    "SJTU",
    "SPRING_SUNDAY",
    "STSPT",
    "SUNNY",
    "TANGPT",
    "TCCF",
    "TEY",
    "TJUPT",
    "TLFBITS",
    "TMPT",
    "TOKYOPT",
    "TOSKY",
    "TTG",
    "U2",
    "UBITS",
    "ULTRAHD",
    "UPXIN",
    "WHUPT",
    "WINTERSAKURA",
    "XDYPT",
    "XINGWAN",
    "XINGYUNGE",
    "YEMAPT",
    "YINGHUA",
    "YINGK",
    "YINGUSKG",
    "ZHUQUE",
    "ZMPT",
    "ZRPT",
)


def upgrade() -> None:
    connection = op.get_bind()
    if connection.dialect.name != "sqlite":
        raise RuntimeError("站点类型容量迁移仅支持 SQLite")
    with op.get_context().autocommit_block():
        connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
        if connection.exec_driver_sql("PRAGMA foreign_keys").scalar_one() != 0:
            raise RuntimeError("无法准备站点表迁移的 SQLite 外键状态")
    try:
        kinds = ", ".join(f"'{kind}'" for kind in _SITE_KINDS)
        with op.batch_alter_table("site", recreate="always") as batch:
            batch.drop_constraint("type", type_="check")
            batch.create_check_constraint("type", f"type IN ({kinds})")
        violations = connection.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
        site_violations = [
            row for row in violations if len(row) >= 3 and (row[0] == "site" or row[2] == "site")
        ]
        if site_violations:
            raise RuntimeError("站点类型扩容后存在站点表外键完整性错误")
        indexes = {row[1] for row in connection.exec_driver_sql("PRAGMA index_list(site)")}
        if "ix_site_type_enabled" not in indexes:
            raise RuntimeError("站点类型扩容后缺少站点索引")
    finally:
        with op.get_context().autocommit_block():
            connection.exec_driver_sql("PRAGMA foreign_keys=ON")
            if connection.exec_driver_sql("PRAGMA foreign_keys").scalar_one() != 1:
                raise RuntimeError("站点类型扩容后无法恢复外键检查")


def downgrade() -> None:
    # 与历史站点容量迁移一致：不重建站点父表、不删除用户数据；
    # 旧代码仍会按自身能力门禁拒绝未知站点类型。
    pass
