"""發佈看護新選單（主選單開 LIFF、SOS 修正點擊區），並重新綁定現有看護。

預設只顯示計畫，不改任何東西：
    python -m Richmenu.publish_caregiver_liff
確認後才真的發佈：
    python -m Richmenu.publish_caregiver_liff --apply

語言依環境變數 CARE_LANGS（預設 en,zh,id,vi）。印尼文、越南文尚未經母語者校對。
舊選單不會刪除。回滾：
    python -m Richmenu.publish_caregiver_liff --rollback
會把看護綁回舊的 caregiver_main，並移除新選單的 alias；之後綁定會自動用舊選單。
"""
import argparse
import os
import re

import requests

from liff.care_api import care_language, care_languages, care_url

from .caregiver_liff_menus import definitions
from .richmenu_common import API_BASE, CHANNEL_ACCESS_TOKEN, create_rich_menu_set
from .richmenu_paths import static_root

IMAGE_DIR = str(static_root(__file__) / "caregiver" / "liff")
HEADERS = {"Authorization": "Bearer " + (CHANNEL_ACCESS_TOKEN or "")}


def caregivers(cursor):
    cursor.execute(
        """
        SELECT u.line_user_id, l.code FROM app_users u JOIN roles r ON r.id=u.role_id
        LEFT JOIN languages l ON l.id=u.language_id
        WHERE u.is_active AND lower(r.code)='caregiver' AND NULLIF(u.line_user_id,'') IS NOT NULL
        """
    )
    return cursor.fetchall()


def alias_menu(name):
    response = requests.get(f"{API_BASE}/richmenu/alias/{name}", headers=HEADERS, timeout=30)
    return response.json()["richMenuId"] if response.status_code == 200 else None


def bulk_link(menu_id, users):
    """綁定選單，回傳實際送出的人數。資料庫裡格式不對的 ID（例如測試資料）先跳過，
    因為只要有一個不對，LINE 就會退回整批。"""
    valid = [user for user in users if re.fullmatch(r"U[0-9a-f]{32}", user)]
    if len(valid) < len(users):
        print(f"略過 {len(users) - len(valid)} 個格式不正確的 LINE User ID")
    users = valid
    for start in range(0, len(users), 500):
        response = requests.post(f"{API_BASE}/richmenu/bulk/link", headers=HEADERS, timeout=30,
                                 json={"richMenuId": menu_id, "userIds": users[start:start + 500]})
        if response.status_code != 202:
            raise RuntimeError(f"綁定失敗：HTTP {response.status_code} {response.text}")
    return len(users)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--apply", action="store_true", help="真的發佈")
    group.add_argument("--rollback", action="store_true", help="看護改回舊選單")
    args = parser.parse_args()
    if not care_url("today"):
        raise SystemExit("請先設定 LIFF_ID。")

    import psycopg2
    connection = psycopg2.connect(os.environ["DATABASE_URL"])
    try:
        with connection, connection.cursor() as cursor:
            users = caregivers(cursor)
    finally:
        connection.close()

    if args.rollback:
        old = alias_menu("caregiver_main")
        if not old:
            raise SystemExit("找不到舊選單 caregiver_main，未變更。")
        linked = bulk_link(old, [row[0] for row in users])
        for language in ("en", "zh", "id", "vi"):
            for name in ("main", "sos"):
                requests.delete(f"{API_BASE}/richmenu/alias/cgl_{name}_{language}", headers=HEADERS, timeout=30)
        print(f"已改回舊選單：{linked} 位看護")
        return

    languages = care_languages()
    print("語言：", "、".join(languages), "；看護人數：", len(users))
    for language in languages:
        for key, item in definitions(language).items():
            print(f"[{key}] alias {item['alias']}，圖片 {item['image']}")
            for area in item["menu"]["areas"]:
                action = area["action"]
                print("   ", area["bounds"], action.get("uri") or action.get("data"))
    if not args.apply:
        print("只顯示計畫，未變更。確認後加上 --apply。")
        return
    for language in languages:
        create_rich_menu_set("caregiver", IMAGE_DIR, definitions(language))
    for language in languages:
        targets = [row[0] for row in users if care_language(row[1]) == language]
        linked = bulk_link(alias_menu(f"cgl_main_{language}"), targets)
        print(f"{language}：已綁定 {linked} 位看護")
    print("完成。")


if __name__ == "__main__":
    main()
