"""只重新發佈長者主選單，讓按鈕改開 LIFF 頁面。圖片不變，子選單不變。

預設只顯示計畫，不改任何東西：
    python -m Richmenu.publish_elder_liff
確認後才真的發佈：
    python -m Richmenu.publish_elder_liff --apply

--apply 會做的事：
1. 用同一張 elder_main_menu.jpg 建立新的主選單（按鈕動作改成 LIFF 網址）。
2. 把 alias elder_main 指到新選單，子選單的「返回」會跟著到新主選單。
3. 把資料庫 rich_menus 裡指向舊主選單的首頁紀錄改成新 ID，新使用者綁到新選單。
4. 把目前長者身分的使用者重新綁到新主選單（每批最多 500 人）。
舊選單不會刪除，需要回滾時把 alias 和 rich_menus 改回舊 ID 即可。
"""
import argparse
import os

import requests

from .patient_richmenu import MENU_DEFINITIONS, find_patient_image_dir
from .richmenu_common import API_BASE, CHANNEL_ACCESS_TOKEN, _request, create_rich_menu_set


def alias_target(name):
    headers = {"Authorization": "Bearer " + CHANNEL_ACCESS_TOKEN}
    return _request("GET", f"{API_BASE}/richmenu/alias/{name}", headers=headers).json()["richMenuId"]


def elder_line_ids(cursor):
    cursor.execute(
        """
        SELECT u.line_user_id FROM app_users u JOIN roles r ON r.id=u.role_id
        WHERE u.is_active AND lower(r.code) IN ('elderly','elder','patient')
          AND u.line_user_id IS NOT NULL AND u.line_user_id <> ''
        """
    )
    return [row[0] for row in cursor.fetchall()]


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", action="store_true", help="真的發佈（沒有這個參數只顯示計畫）")
    args = parser.parse_args()

    if not os.getenv("LIFF_ID", "").strip():
        raise SystemExit("請先設定 LIFF_ID，否則主選單會維持原本的子選單。")
    definition = MENU_DEFINITIONS["main"]
    image = os.path.join(find_patient_image_dir(), definition["image"])
    if not os.path.isfile(image):
        raise SystemExit(f"找不到新主選單圖：{image}（請放 2500x1686 的 elder_main_menu_b.jpg）")
    try:
        from PIL import Image
    except ImportError:
        print("沒有安裝 Pillow，略過圖片尺寸檢查；請自行確認圖是 2500x1686。")
    else:
        with Image.open(image) as picture:
            if picture.size != (2500, 1686):
                raise SystemExit(f"新主選單圖尺寸是 {picture.size}，需要 2500x1686，否則 LINE 會拒收。")
    uri_areas = [a["action"]["uri"] for a in definition["menu"]["areas"] if a["action"]["type"] == "uri"]
    old_id = alias_target("elder_main")
    print("目前 elder_main：", old_id)
    print("新主選單會開啟：")
    for uri in uri_areas:
        print("  ", uri)

    import psycopg2
    connection = psycopg2.connect(os.environ["DATABASE_URL"])
    try:
        with connection, connection.cursor() as cursor:
            users = elder_line_ids(cursor)
        print(f"將重新綁定的長者使用者：{len(users)} 人")
        if not args.apply:
            print("只顯示計畫，未變更。確認後加上 --apply。")
            return

        new_id = create_rich_menu_set("elderly", find_patient_image_dir(), {"main": definition})["main"]
        if alias_target("elder_main") != new_id:
            raise RuntimeError("alias elder_main 沒有指到新選單，已停止。")
        with connection, connection.cursor() as cursor:
            cursor.execute(
                "UPDATE rich_menus SET line_rich_menu_id=%s, updated_at=CURRENT_TIMESTAMP "
                "WHERE line_rich_menu_id=%s",
                (new_id, old_id),
            )
            print("rich_menus 更新筆數：", cursor.rowcount)
        headers = {"Authorization": "Bearer " + CHANNEL_ACCESS_TOKEN, "Content-Type": "application/json"}
        for start in range(0, len(users), 500):
            # bulk link 成功時回 202，_request 只接受 200/201，所以這裡自己檢查。
            response = requests.post(f"{API_BASE}/richmenu/bulk/link", headers=headers, timeout=30,
                                     json={"richMenuId": new_id, "userIds": users[start:start + 500]})
            if response.status_code != 202:
                raise RuntimeError(f"重新綁定失敗：HTTP {response.status_code} {response.text}")
        print("完成。新主選單：", new_id, "；舊主選單（回滾用）：", old_id)
    finally:
        connection.close()


if __name__ == "__main__":
    main()
