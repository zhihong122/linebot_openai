"""看護新選單：六格都直接開 LIFF 頁面，SOS 也是，沒有子選單。

點擊區照圖片格線設定，互不重疊，也沒有留空。
SOS 頁面的 119 按鈕不等名單載入就能按，見 liff/web/care/care.js。
"""
from liff.care_api import care_url

SIZE = {"width": 2500, "height": 1686}
HEADER = 254
ROW = (SIZE["height"] - HEADER) // 2


def _area(x, y, width, height, action):
    return {"bounds": {"x": x, "y": y, "width": width, "height": height}, "action": action}


def definitions(language):
    def page(name):
        url = care_url(name)
        if not url:
            raise RuntimeError("請先設定 LIFF_ID")
        return {"type": "uri", "label": name, "uri": url}

    third = [(0, 833), (833, 834), (1667, 833)]
    main = [
        page("today"), page("medicines"), page("photo"),
        page("report"), page("calendar"), page("sos"),
    ]

    def menu(name, areas):
        return {"menu": {"size": SIZE, "selected": True, "name": f"Caregiver LIFF {name} {language}",
                         "chatBarText": "選單" if language == "zh" else "Menu", "areas": areas},
                "image": f"{name}_{language}.jpg", "alias": f"cgl_{name}_{language}"}

    return {
        f"main_{language}": menu("main", [
            _area(*[(third[i % 3][0]), HEADER + ROW * (i // 3), third[i % 3][1], ROW], action)
            for i, action in enumerate(main)
        ] + [_area(1460, 0, 1040, HEADER, page("patients"))]),
    }
