"""就診時間線：把服藥回報、不舒服回報、穿戴裝置與健康 App 的量測排在同一條時間軸上。

產出一頁可列印的網頁，透過有效期 24 小時的連結給醫師看；家屬產生的連結另外可以
下載 A4 PDF（timeline_pdf.py）。只呈現時間上的對應與統計，不判斷異常、不推論因果。
"""
import html
import re
import secrets
import urllib.parse
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from statistics import mean

from flask import make_response

from Health_Adapter.health_store import TAIPEI_TZ, hash_secret

LINK_HOURS = 24
DEFAULT_DAYS = 7
BEFORE = timedelta(hours=1)
AFTER = timedelta(hours=4)
BUCKET_MINUTES = 5
MAX_TABLE_ROWS = 20
MAX_REPORT_ROWS = 15
DAYS = (7, 30)
LATE_AFTER = timedelta(minutes=30)
SLOTS = (("breakfast", "早餐"), ("lunch", "午餐"), ("dinner", "晚餐"), ("bedtime", "睡前"))
MARKS = {"given": ("✓", "有登記"), "late": ("晚", "晚登記"), "missed": ("漏", "漏服"), "skipped": ("略", "略過"),
         "none": ("–", "沒有紀錄"), "": ("", "沒有排程或還沒到")}
# 這些回報不是身體不舒服，圖和表都分開列。
NOT_SYMPTOMS = {"拒絕服藥", "找不到藥", "其他狀況"}
ROLE_NAMES = {"caregiver": "看護", "family": "家屬", "elderly": "長者", "elder": "長者", "patient": "長者"}
TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{30,80}")
TAKEN_STATUSES = {"taken", "late"}


# =========================================================
# 連結
# =========================================================

def create_link(cursor, patient_id, created_by=None, days=DEFAULT_DAYS, hours=LINK_HOURS, pdf=False):
    """pdf=True 只給家屬用：同一個連結可以下載 PDF。"""
    token = secrets.token_urlsafe(32)
    cursor.execute("DELETE FROM health_timeline_links WHERE expires_at < now()")
    cursor.execute(
        """INSERT INTO health_timeline_links (token_hash, patient_id, created_by, days, pdf, expires_at)
           VALUES (%s,%s,%s,%s,%s, now() + %s * INTERVAL '1 hour')""",
        (hash_secret(token), patient_id, created_by, days, pdf, hours),
    )
    return token


def resolve_link(cursor, token):
    if not token or not TOKEN_RE.fullmatch(token):
        return None
    cursor.execute(
        """SELECT patient_id, days, created_at, expires_at, pdf FROM health_timeline_links
           WHERE token_hash=%s AND expires_at > now()""",
        (hash_secret(token),),
    )
    row = cursor.fetchone()
    if not row:
        return None
    return {"patient_id": row[0], "days": row[1], "created_at": row[2], "expires_at": row[3], "pdf": row[4]}


def period(days, now=None):
    """含今天共 days 天，從第一天 00:00（台灣時間）開始。"""
    end = now or datetime.now(timezone.utc)
    first = end.astimezone(TAIPEI_TZ).replace(hour=0, minute=0, second=0, microsecond=0)
    return first - timedelta(days=days - 1), end


# =========================================================
# 讀取資料
# =========================================================

def who(role, name):
    return " ".join(filter(None, (ROLE_NAMES.get(role), name)))


def load(cursor, patient_id, start, end):
    cursor.execute(
        """SELECT COALESCE(NULLIF(p.full_name,''), NULLIF(u.display_name,''), '長者')
           FROM patients p LEFT JOIN app_users u ON u.id = p.linked_user_id WHERE p.id=%s""",
        (patient_id,),
    )
    row = cursor.fetchone()
    name = row[0] if row else "長者"

    cursor.execute(
        """SELECT ml.scheduled_at, ml.taken_at, ml.status::text,
                  COALESCE(m.medication_name, '未命名藥物'), ms.meal_slot, lower(r.code), NULLIF(u.display_name,'')
           FROM medication_logs ml LEFT JOIN medications m ON m.id = ml.medication_id
           LEFT JOIN medication_schedules ms ON ms.id = ml.schedule_id
           LEFT JOIN app_users u ON u.id = ml.reported_by LEFT JOIN roles r ON r.id = u.role_id
           WHERE ml.patient_id=%s AND ml.scheduled_at >= %s AND ml.scheduled_at < %s
           ORDER BY ml.scheduled_at""",
        (patient_id, start, end),
    )
    doses = [{"scheduled_at": r[0], "taken_at": r[1], "status": r[2], "medication": r[3],
              "slot": r[4], "by": who(r[5], r[6])} for r in cursor.fetchall()]

    cursor.execute(
        """SELECT ar.occurred_at, ar.report_type, ar.severity, ar.description, lower(r.code), NULLIF(u.display_name,'')
           FROM abnormal_reports ar LEFT JOIN app_users u ON u.id = ar.reported_by LEFT JOIN roles r ON r.id = u.role_id
           WHERE ar.patient_id=%s AND ar.is_active=TRUE AND ar.occurred_at >= %s AND ar.occurred_at < %s
           ORDER BY ar.occurred_at""",
        (patient_id, start, end),
    )
    symptoms = [{"at": r[0], "type": r[1] or "其他不舒服", "severity": r[2],
                 "description": r[3], "by": who(r[4], r[5])} for r in cursor.fetchall()]

    cursor.execute(
        """SELECT metric, value, measured_at, source FROM health_measurements
           WHERE patient_id=%s AND measured_at >= %s AND measured_at < %s
             AND metric IN ('heart_rate','spo2','bp_systolic','bp_diastolic','blood_glucose')
           ORDER BY measured_at""",
        (patient_id, start - BEFORE, end),
    )
    measurements = defaultdict(list)
    for metric, value, at, source in cursor.fetchall():
        measurements[metric].append((at, float(value), source))
    return {"name": name, "doses": doses, "symptoms": symptoms,
            "measurements": dict(measurements)}


# =========================================================
# 整理（純函式，方便測試）
# =========================================================

def bucket(points, minutes=BUCKET_MINUTES):
    """把心率樣本依 5 分鐘分組取平均，回傳 [(時間, 平均)]，依時間排序。"""
    groups = defaultdict(list)
    for at, value, _source in points:
        at = at.astimezone(timezone.utc)
        floor = at - timedelta(minutes=at.minute % minutes, seconds=at.second,
                               microseconds=at.microsecond)
        groups[floor].append(value)
    return sorted((at, mean(values)) for at, values in groups.items())


def dose_events(doses):
    """已回報服藥的紀錄依回報時間（到分鐘）合併；同一刻回報的多種藥算一個事件。"""
    events = {}
    for dose in doses:
        if dose["status"] not in TAKEN_STATUSES or not dose["taken_at"]:
            continue
        key = dose["taken_at"].astimezone(timezone.utc).replace(second=0, microsecond=0)
        events.setdefault(key, []).append(dose)
    return [{"at": at, "medications": sorted({d["medication"] for d in items}),
             "by": "、".join(sorted({d.get("by") for d in items} - {None, ""}))}
            for at, items in sorted(events.items())]


def _within(points, start, end):
    return [p for p in points if start <= p[0] < end]


def blood_pressure(measurements):
    """把同一時間的收縮壓、舒張壓配成一筆；同時量到的脈搏一起帶出。"""
    dia = {at: value for at, value, _ in measurements.get("bp_diastolic", [])}
    pulse = {at: value for at, value, _ in measurements.get("heart_rate", [])}
    return [{"at": at, "systolic": value, "diastolic": dia.get(at), "pulse": pulse.get(at)}
            for at, value, _ in measurements.get("bp_systolic", [])]


def windows(events, measurements, symptoms):
    heart = measurements.get("heart_rate", [])
    spo2 = measurements.get("spo2", [])
    pressures = blood_pressure(measurements)
    rows = []
    for event in events:
        at = event["at"]
        before = [v for _, v, _ in _within(heart, at - BEFORE, at)]
        after = [v for _, v, _ in _within(heart, at, at + AFTER)]
        oxygen = [v for _, v, _ in _within(spo2, at, at + AFTER)]
        rows.append({
            **event,
            "hr_before": mean(before) if before else None,
            "hr_after": mean(after) if after else None,
            "hr_after_min": min(after) if after else None,
            "hr_after_max": max(after) if after else None,
            "spo2_after_min": min(oxygen) if oxygen else None,
            "symptoms": [s for s in symptoms if at <= s["at"] < at + AFTER],
            "pressures": [p for p in pressures if at - BEFORE <= p["at"] < at + AFTER],
        })
    return rows


def dose_status(dose):
    status = dose["status"] or "scheduled"
    if status == "taken" and dose["taken_at"] and dose["taken_at"] - dose["scheduled_at"] > LATE_AFTER:
        return "late"
    return status


def slot_of(dose):
    if dose.get("slot") in dict(SLOTS):
        return dose["slot"]
    hour = dose["scheduled_at"].astimezone(TAIPEI_TZ).hour
    return "breakfast" if 4 <= hour < 11 else "lunch" if 11 <= hour < 16 else "dinner" if 16 <= hour < 21 else "bedtime"


def dose_grid(doses, start, end):
    """每天每個時段一格；同時段有任何一種藥沒登記，就算沒有紀錄。還沒過 30 分鐘的不算。"""
    order = ("given", "late", "skipped", "missed", "none")
    cells = {}
    for dose in doses:
        status = dose_status(dose)
        mark = {"taken": "given", "scheduled": "none"}.get(status, status)
        if mark not in order or (mark == "none" and dose["scheduled_at"] > end - LATE_AFTER):
            continue
        key = (dose["scheduled_at"].astimezone(TAIPEI_TZ).date(), slot_of(dose))
        if key not in cells or order.index(mark) > order.index(cells[key]):
            cells[key] = mark
    first, last = start.astimezone(TAIPEI_TZ).date(), end.astimezone(TAIPEI_TZ).date()
    days = [first + timedelta(days=i) for i in range((last - first).days + 1)]
    rows = [{"slot": slot, "name": name, "cells": [cells.get((day, slot), "") for day in days]}
            for slot, name in SLOTS]
    return {"days": days, "rows": [row for row in rows if any(row["cells"])]}


def coverage(heart_buckets, start, end):
    total = int((end - start).total_seconds() // (BUCKET_MINUTES * 60)) or 1
    covered = sum(1 for at, _ in heart_buckets if start <= at < end)
    return min(covered / total, 1.0)


def build(data, start, end, medicines=()):
    heart = bucket(data["measurements"].get("heart_rate", []))
    events = dose_events(data["doses"])
    grid = dose_grid(data["doses"], start, end)
    marks = [mark for row in grid["rows"] for mark in row["cells"] if mark]
    symptoms = [s for s in data["symptoms"] if s["type"] not in NOT_SYMPTOMS]
    return {
        "name": data["name"],
        "start": start,
        "end": end,
        "heart": heart,
        "coverage": coverage(heart, start, end),
        "events": events,
        "rows": windows(events, data["measurements"], symptoms),
        "grid": grid,
        "registered": sum(mark in {"given", "late"} for mark in marks),
        "expected": len(marks),
        "medicines": list(medicines),
        "symptoms": symptoms,
        "refusals": [s for s in data["symptoms"] if s["type"] in NOT_SYMPTOMS],
        "pressures": blood_pressure(data["measurements"]),
        "glucose": data["measurements"].get("blood_glucose", []),
        "spo2_count": len(data["measurements"].get("spo2", [])),
    }


# =========================================================
# 呈現
# =========================================================

def _e(value):
    return html.escape(str(value), quote=True)


def _t(moment, fmt="%m/%d %H:%M"):
    return moment.astimezone(TAIPEI_TZ).strftime(fmt)


def long_report(report):
    return report["end"] - report["start"] > timedelta(days=10)


def chart_lines(report):
    """心率折線的分段。30 天改用每小時平均；沒有配戴的時段斷開，不連線。"""
    points, gap = report["heart"], timedelta(minutes=30)
    if long_report(report):
        points, gap = bucket([(at, value, None) for at, value in points], 60), timedelta(minutes=70)
    segments, previous = [], None
    for at, value in points:
        if at < report["start"]:
            continue
        if previous is None or at - previous > gap:
            segments.append([])
        segments[-1].append((at, value))
        previous = at
    return segments


def chart_scale(report):
    values = [value for _, value in report["heart"]]
    return min(values + [60]) // 10 * 10 - 10, -(-max(values + [100]) // 10) * 10 + 10


def chart_days(report, every):
    day, index = report["start"].astimezone(TAIPEI_TZ).replace(hour=0, minute=0, second=0, microsecond=0), 0
    while day < report["end"]:
        if day >= report["start"] and index % every == 0:
            yield day
        day, index = day + timedelta(days=1), index + 1


def chart(report, width=1000, height=250, font=14, every=None):
    start, end = report["start"], report["end"]
    left, right, top, bottom = font * 2.6, 6, 26, font * 2
    span = (end - start).total_seconds()
    low, high = chart_scale(report)
    every = every or (3 if long_report(report) else 1)

    def x(at):
        return left + (at - start).total_seconds() / span * (width - left - right)

    def y(value):
        return top + (high - value) / (high - low) * (height - top - bottom)

    parts = [f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="心率折線與服藥、回報時間" '
             f'font-size="{font}" font-family="sans-serif">']
    for tick in range(int(low), int(high) + 1, 20):
        parts.append(f'<path d="M{left:.0f} {y(tick):.1f}H{width-right}" stroke="#dfe3e8"/>'
                     f'<text x="{left-5:.0f}" y="{y(tick)+font*.35:.1f}" text-anchor="end" fill="#555">{tick:.0f}</text>')
    for day in chart_days(report, every):
        parts.append(f'<path d="M{x(day):.1f} {top}V{height-bottom:.0f}" stroke="#b9bec5" stroke-dasharray="2 3"/>')
        if x(day) + font * 2.8 < width:
            parts.append(f'<text x="{x(day)+2:.1f}" y="{height-5}" fill="#444">{day.month}/{day.day}</text>')
    for event in report["events"]:
        parts.append(f'<path d="M{x(event["at"]):.1f} {top}V{height-bottom:.0f}" stroke="#3d7fd9" opacity=".5"/>')
    for segment in chart_lines(report):
        points = " ".join(f"{x(at):.1f},{y(value):.1f}" for at, value in segment)
        if len(segment) == 1:
            parts.append(f'<circle cx="{x(segment[0][0]):.1f}" cy="{y(segment[0][1]):.1f}" r="1.5" fill="#c0392b"/>')
        else:
            parts.append(f'<polyline points="{points}" fill="none" stroke="#c0392b" stroke-width="1.3"/>')
    if not report["heart"]:
        parts.append(f'<text x="{(left+width)/2:.0f}" y="{height/2:.0f}" text-anchor="middle" fill="#555">這段期間沒有心率資料</text>')
    for item in report["refusals"]:
        parts.append(f'<rect x="{x(item["at"])-6:.1f}" y="6" width="12" height="12" fill="#5b4694">'
                     f'<title>{_e(_t(item["at"]))} {_e(item["type"])}</title></rect>')
    for item in report["symptoms"]:
        parts.append(f'<path d="M{x(item["at"])-7:.1f} 5h14l-7 13z" fill="#d35400">'
                     f'<title>{_e(_t(item["at"]))} {_e(item["type"])}</title></path>')
    return "".join(parts) + "</svg>"


# 表格內容（文字），網頁和 PDF 共用，兩邊才會一樣。
CHART_LEGEND = (("#c0392b", "━ 心率"), ("#2a62b0", "│ 服藥登記"), ("#a84300", "▼ 不舒服"), ("#5b4694", "■ 無法給藥"))
GRID_NOTE = "✓ 有登記　晚：超過 30 分鐘　–：沒有紀錄（不等於漏服）　空白：沒有排程或還沒到"
NOTE = ("服藥時間是在 LINE 登記的時間，可能晚於實際吞服。心率、血氧來自消費型穿戴裝置，不是醫療器材，"
        "沒有配戴的時段沒有資料。本表只呈現時間上的先後，不代表藥物與症狀之間有因果關係，也不判斷數值是否異常。")


def _v(value, suffix=""):
    return "無資料" if value is None else f"{value:.0f}{suffix}"


def _bp(item):
    return f"{item['systolic']:.0f}/" + ("?" if item["diastolic"] is None else f"{item['diastolic']:.0f}")


def heading(report):
    return (f"期間 {_t(report['start'], '%Y/%m/%d')} 到 {_t(report['end'], '%Y/%m/%d %H:%M')}，"
            f"心率資料涵蓋 {report['coverage']*100:.0f}% 的時段，血氧 {report['spo2_count']} 筆")


def tables(report):
    """{名稱: (標題, 欄位, 列, 沒有資料時的文字)}"""
    def reports(items):
        return [(_t(s["at"]), s["type"], (s["description"] or "")[:80] if s["description"] != s["type"] else "",
                 s.get("by") or "") for s in list(reversed(items))[:MAX_REPORT_ROWS]]

    def count(items):
        extra = f"，列出最近 {MAX_REPORT_ROWS} 筆" if len(items) > MAX_REPORT_ROWS else ""
        return f"（{len(items)} 筆{extra}）"

    vitals = [(p["at"], "血壓", f"{_bp(p)} mmHg" + (f"，脈搏 {p['pulse']:.0f}" if p["pulse"] is not None else ""))
              for p in report["pressures"]] + [(at, "血糖", f"{value:.0f} mg/dL") for at, value, _ in report["glucose"]]
    vitals.sort(key=lambda item: item[0], reverse=True)
    rows = list(reversed(report["rows"]))
    shown = rows[:MAX_TABLE_ROWS]
    return {
        "medicines": ("目前用藥", ("藥名", "含量", "用法", "剩餘"),
                      [(m["name"], m["dosage"], m["usage"], m["left"]) for m in report["medicines"]], "沒有使用中的藥物資料。"),
        "symptoms": (f"不舒服回報{count(report['symptoms'])}", ("時間", "狀況", "說明", "回報人"), reports(report["symptoms"]), "無"),
        "refusals": (f"無法給藥與其他{count(report['refusals'])}", ("時間", "狀況", "說明", "回報人"), reports(report["refusals"]), "無"),
        "vitals": ("血壓、血糖", ("時間", "項目", "數值"), [(_t(at), kind, text) for at, kind, text in vitals[:MAX_REPORT_ROWS]],
                   "這段期間沒有同步資料。血壓計或血糖機同步到健康 App 後會列在這裡。"),
        "windows": (f"每次服藥前 1 小時與後 4 小時（最近 {len(shown)} 次，共 {len(rows)} 次）",
                    ("登記時間", "藥物", "前 1 小時心率", "後 4 小時心率（最低到最高）", "後 4 小時血氧最低", "後 4 小時內不舒服", "前後血壓", "登記人"),
                    [(_t(row["at"]), "、".join(row["medications"]), _v(row["hr_before"]),
                      _v(row["hr_after"]) + ("" if row["hr_after"] is None else f"（{row['hr_after_min']:.0f} 到 {row['hr_after_max']:.0f}）"),
                      _v(row["spo2_after_min"], "%"),
                      "；".join(f"{_t(s['at'], '%H:%M')} {s['type']}" for s in row["symptoms"]) or "無",
                      "；".join(f"{_t(p['at'], '%H:%M')} {_bp(p)}" for p in row["pressures"]) or "無資料", row.get("by") or "")
                     for row in shown], "這段期間沒有已登記的服藥紀錄。"),
    }


STYLE = """
@page { size: A4; margin: 12mm; }
* { box-sizing: border-box; }
body { font-family: "Noto Sans TC","PingFang TC","Microsoft JhengHei",sans-serif; color:#1b1b1b;
       margin: 0 auto; max-width: 1000px; padding: 14px; font-size: 14px; line-height: 1.5; }
h1 { font-size: 22px; margin: 0 0 2px; } h2 { font-size: 17px; margin: 18px 0 6px; } p { margin: 4px 0; }
.meta, .lg { color:#444; } .lg span { margin-right: 14px; font-weight: 700; white-space: nowrap; }
.note { border:1px solid #d9c27a; background:#fff9e6; padding:7px 10px; margin-top:8px; }
.tw { overflow-x: auto; } .wide { min-width: 620px; } table.wide { min-width: 860px; } svg { width:100%; height:auto; display:block; }
table { border-collapse: collapse; width:100%; } th, td { border:1px solid #ccc; padding:4px 6px; text-align:left; vertical-align:top; }
th { background:#f2f2f2; } .na { color:#555; } tr { break-inside: avoid; }
.mx { width:100%; table-layout: fixed; } .mx td, .mx th { text-align:center; padding:3px 0; border-color:#fff; }
.mx th { background:none; font-size:12px; } .given { background:#cfeeda; color:#0f4a24; } .late { background:#ffe0b8; color:#6b3300; }
.missed, .none { background:#f6d3d9; color:#7a1226; } .skipped { background:#e3e0f0; color:#3f2f73; } .blank { background:#f1f3f5; }
.cols { display:grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 380px), 1fr)); gap: 0 18px; }
.dl { display:inline-block; margin-top:10px; padding:10px 18px; border-radius:10px; background:#137a37; color:#fff; font-weight:700; text-decoration:none; }
@media print { body { padding:0; font-size:11px; } .noprint { display:none; } }
"""


def grid_html(report):
    days = report["grid"]["days"]
    if not report["grid"]["rows"]:
        return "<p class='na'>這段期間沒有服藥排程或登記紀錄。</p>"
    short = len(days) > 10
    head = "".join(f"<th>{day.day if short else f'{day.month}/{day.day}'}</th>" for day in days)
    body = "".join(
        f"<tr><th>{row['name']}</th>" + "".join(
            f"<td class='{mark or 'blank'}' title='{day.month}/{day.day} {row['name']}：{MARKS[mark][1]}'>{MARKS[mark][0]}</td>"
            for day, mark in zip(days, row["cells"])) + "</tr>" for row in report["grid"]["rows"])
    return f"<table class='mx'><tr><th></th>{head}</tr>{body}</table>"


def _table(item):
    title, columns, rows, empty = item
    if not rows:
        return f"<h2>{_e(title)}</h2><p class='na'>{_e(empty)}</p>"
    wide = " class='wide'" if len(columns) > 4 else ""
    return (f"<h2>{_e(title)}</h2><div class='tw'><table{wide}><tr>" + "".join(f"<th>{_e(c)}</th>" for c in columns) + "</tr>"
            + "".join("<tr>" + "".join(f"<td>{_e(c)}</td>" for c in row) + "</tr>" for row in rows) + "</table></div>")


def render(report, generated_at=None, pdf_url=None):
    generated_at = generated_at or datetime.now(timezone.utc)
    part = tables(report)
    legend = "".join(f"<span style='color:{color}'>{text}</span>" for color, text in CHART_LEGEND)
    return "".join([
        "<!doctype html><html lang='zh-Hant'><head><meta charset='utf-8'>",
        "<meta name='viewport' content='width=device-width, initial-scale=1'>",
        "<meta name='robots' content='noindex,nofollow'>",
        f"<title>看診資料：{_e(report['name'])}</title><style>{STYLE}</style></head><body>",
        f"<h1>服藥與身體數據時間線：{_e(report['name'])}</h1>",
        f"<div class='meta'>{_e(heading(report))}，產生於 {_e(_t(generated_at, '%Y/%m/%d %H:%M'))}</div>",
        f"<a class='dl noprint' href='{_e(pdf_url)}'>下載 PDF</a>" if pdf_url else "",
        f"<div class='note'>{NOTE}</div>",
        _table(part["medicines"]),
        f"<h2>心率與事件（{'每小時' if long_report(report) else '每 5 分鐘'}平均）</h2><p class='lg'>{legend}</p>",
        f"<div class='tw'><div class='wide'>{chart(report)}</div></div>",
        f"<h2>服藥登記：{report['registered']}／{report['expected']} 次</h2><p class='lg'>{GRID_NOTE}</p>",
        f"<div class='tw'><div class='wide'>{grid_html(report)}</div></div>",
        "<div class='cols'><div>", _table(part["symptoms"]), "</div><div>", _table(part["refusals"]), "</div></div>",
        _table(part["vitals"]), _table(part["windows"]),
        "<p class='noprint meta'>此連結 24 小時內有效，請只提供給看診醫師。</p></body></html>",
    ])


# =========================================================
# Flask 路由
# =========================================================

def page(body, status=200):
    response = make_response(body, status)
    response.headers["Content-Type"] = "text/html; charset=utf-8"
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Content-Security-Policy"] = (
        "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'")
    return response


def report_for(cursor, patient_id, days, medicines=None, now=None):
    start, end = period(days, now)
    return build(load(cursor, patient_id, start, end), start, end, medicines(patient_id) if medicines else ())


def register_timeline(app, get_db_connection, refresh=None, medicines=None, now=None):
    """refresh(patient_id)：開啟頁面前先向 Google Health 同步，失敗不影響顯示。
    medicines(patient_id)：目前用藥的列表。now()：目前時間，測試用。"""

    def link_for(token):
        connection = get_db_connection()
        try:
            with connection, connection.cursor() as cursor:
                return resolve_link(cursor, token)
        finally:
            connection.close()

    def current_medicines(patient_id):
        try:
            return medicines(patient_id) if medicines else ()
        except Exception:
            app.logger.warning("Health timeline medicines failed")
            return ()

    def load_report(token):
        """連結有效時回傳 (link, report)，否則 None。"""
        link = link_for(token) if TOKEN_RE.fullmatch(token or "") else None
        if not link:
            return None
        if refresh:
            try:
                refresh(link["patient_id"])
            except Exception:
                app.logger.warning("Health timeline refresh failed")
        connection = get_db_connection()
        try:
            with connection, connection.cursor() as cursor:
                return link, report_for(cursor, link["patient_id"], link["days"], current_medicines, now() if now else None)
        finally:
            connection.close()

    expired = "<p>連結已失效或不存在，請回 LINE 重新匯出。</p>"

    @app.route("/health/timeline/<token>", methods=["GET"])
    def health_timeline(token):
        try:
            found = load_report(token)
            if not found:
                return page(expired, 404)
            link, report = found
            return page(render(report, report["end"], f"/health/timeline/{token}/report.pdf" if link["pdf"] else None))
        except Exception as error:
            app.logger.error("Health timeline render failed: %s", type(error).__name__)
            return page("<p>時間線產生失敗，請稍後再試。</p>", 500)

    @app.route("/health/timeline/<token>/report.pdf", methods=["GET"])
    def health_timeline_pdf(token):
        """只有家屬產生的連結可以下載。"""
        try:
            link = link_for(token) if TOKEN_RE.fullmatch(token or "") else None
            if not link or not link["pdf"]:
                return page(expired, 404)
            from Health_Adapter.timeline_pdf import render_pdf
            _, report = load_report(token)
            response = page(render_pdf(report, report["end"]))
        except Exception as error:
            app.logger.error("Health timeline PDF failed: %s", type(error).__name__)
            return page("<p>PDF 產生失敗，請稍後再試。</p>", 500)
        name = f"看診資料_{_t(report['end'], '%Y%m%d')}_{link['days']}天.pdf"
        response.headers["Content-Type"] = "application/pdf"
        response.headers["Content-Disposition"] = (
            f"attachment; filename=\"report.pdf\"; filename*=UTF-8''{urllib.parse.quote(name)}")
        return response
