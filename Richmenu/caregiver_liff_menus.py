"""看護新選單：主選單開 LIFF 頁面，SOS 留在選單裡（不用等網頁載入）。

點擊區照圖片格線設定，互不重疊，也沒有留空。SOS 沒有 119 之類的撥號按鈕。
"""
from liff.care_api import care_url

SIZE = {"width": 2500, "height": 1686}
HEADER = 254
ROW = (SIZE["height"] - HEADER) // 2


def _area(x, y, width, height, action):
    return {"bounds": {"x": x, "y": y, "width": width, "height": height}, "action": action}


def _switch(name, language):
    return {"type": "richmenuswitch", "richMenuAliasId": f"cgl_{name}_{language}", "data": f"switch-to-caregiver-{name}"}


def definitions(language):
    """先建 SOS、再建主選單；alias 都存在後，互相切換才會有效。"""
    def page(name):
        url = care_url(name)
        if not url:
            raise RuntimeError("請先設定 LIFF_ID")
        return {"type": "uri", "label": name, "uri": url}

    third = [(0, 833), (833, 834), (1667, 833)]
    main = [
        page("today"), page("medicines"), page("photo"),
        page("report"), page("calendar"), _switch("sos", language),
    ]
    sos = [
        {"type": "postback", "label": "Contact 1", "data": "action=caregiver_sos_contact&contact=1", "displayText": "SOS: Contact 1"},
        {"type": "postback", "label": "Contact 2", "data": "action=caregiver_sos_contact&contact=2", "displayText": "SOS: Contact 2"},
        {"type": "postback", "label": "Notify all", "data": "action=caregiver_sos_notify_all", "displayText": "SOS: Notify all"},
        _switch("main", language),
    ]

    def menu(name, areas):
        return {"menu": {"size": SIZE, "selected": True, "name": f"Caregiver LIFF {name} {language}",
                         "chatBarText": "選單" if language == "zh" else "Menu", "areas": areas},
                "image": f"{name}_{language}.jpg", "alias": f"cgl_{name}_{language}"}

    return {
        f"sos_{language}": menu("sos", [
            _area(1250 * (i % 2), HEADER + ROW * (i // 2), 1250, ROW, action) for i, action in enumerate(sos)
        ]),
        f"main_{language}": menu("main", [
            _area(*[(third[i % 3][0]), HEADER + ROW * (i // 3), third[i % 3][1], ROW], action)
            for i, action in enumerate(main)
        ] + [_area(1460, 0, 1040, HEADER, page("patients"))]),
    }
