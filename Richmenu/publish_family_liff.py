"""發佈家屬新選單（6 格直接開 LIFF），並重新綁定現有家屬。

預設只顯示計畫，不改任何東西：
    python -m Richmenu.publish_family_liff
確認後才真的發佈：
    python -m Richmenu.publish_family_liff --apply

舊選單不會刪除。還原：
    python -m Richmenu.publish_family_liff --rollback
會把家屬綁回舊的 family_main，並移除新選單的 alias；之後綁定會自動用舊選單。
"""
import argparse
import os

import requests

from liff.care_api import care_url

from .family_liff_menu import ALIAS, definitions
from .publish_caregiver_liff import HEADERS, alias_menu, bulk_link
from .richmenu_common import API_BASE, create_rich_menu_set
from .richmenu_paths import static_root

IMAGE_DIR = str(static_root(__file__) / "family" / "liff")
OLD_ALIAS = "family_main"


def family_users(cursor):
    cursor.execute(
        """
        SELECT u.line_user_id FROM app_users u JOIN roles r ON r.id=u.role_id
        WHERE u.is_active AND lower(r.code)='family' AND NULLIF(u.line_user_id,'') IS NOT NULL
        """
    )
    return [row[0] for row in cursor.fetchall()]


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--apply", action="store_true", help="真的發佈")
    group.add_argument("--rollback", action="store_true", help="家屬改回舊選單")
    args = parser.parse_args()
    if not care_url("family"):
        raise SystemExit("請先設定 LIFF_ID。")

    import psycopg2
    connection = psycopg2.connect(os.environ["DATABASE_URL"])
    try:
        with connection, connection.cursor() as cursor:
            users = family_users(cursor)
    finally:
        connection.close()

    old = alias_menu(OLD_ALIAS)
    if args.rollback:
        if not old:
            raise SystemExit(f"找不到舊選單 {OLD_ALIAS}，未變更。")
        # 先移除 alias，還原途中新綁定的人才不會又拿到新選單。
        response = requests.delete(f"{API_BASE}/richmenu/alias/{ALIAS}", headers=HEADERS, timeout=30)
        if response.status_code not in (200, 404):
            raise SystemExit(f"移除 alias 失敗：HTTP {response.status_code}，未變更。")
        if users:
            bulk_link(old, users)
        print(f"已改回舊選單：{len(users)} 位家屬")
        return

    menu = definitions()
    print("家屬人數：", len(users), "；舊選單：", old or "找不到（之後無法用 --rollback 還原）")
    for area in menu["main"]["menu"]["areas"]:
        print("   ", area["action"]["label"], area["action"]["uri"])
    if not args.apply:
        print("只顯示計畫，未變更。確認後加上 --apply。")
        return
    new = create_rich_menu_set("family", IMAGE_DIR, menu)["main"]
    if users:
        bulk_link(new, users)
    print(f"完成。已綁定 {len(users)} 位家屬。")


if __name__ == "__main__":
    main()
