"""家屬新主選單：一張圖 6 格，每格直接開 LIFF 頁面，沒有子選單。"""
from liff.care_api import care_url

from .caregiver_liff_menus import HEADER, ROW, SIZE, _area

ALIAS = "faml_main"
IMAGE = "main_zh.jpg"
# 順序就是圖片上由左到右、由上到下的順序：(頁面, 名稱)
TILES = (
    ("family", "今日狀況"), ("history", "服藥紀錄"), ("medicines", "藥物"),
    ("calendar", "行事曆"), ("summary", "看診摘要"), ("settings", "家庭與設定"),
)


def definitions():
    if not care_url("family"):
        raise RuntimeError("請先設定 LIFF_ID")
    columns = [(0, 833), (833, 834), (1667, 833)]
    areas = [
        _area(columns[i % 3][0], HEADER + ROW * (i // 3), columns[i % 3][1], ROW,
              {"type": "uri", "label": label, "uri": care_url(page)})
        for i, (page, label) in enumerate(TILES)
    ]
    return {"main": {"menu": {"size": SIZE, "selected": True, "name": "Family LIFF main",
                              "chatBarText": "選單", "areas": areas},
                     "image": IMAGE, "alias": ALIAS}}
