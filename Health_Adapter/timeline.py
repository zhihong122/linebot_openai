"""就診時間線：把服藥回報、不舒服回報、穿戴裝置與健康 App 的量測排在同一條時間軸上。

產出一頁可列印的網頁（瀏覽器可「列印 → 另存 PDF」），透過有效期 24 小時的
連結給醫師看。只呈現時間上的對應與統計，不判斷異常、不推論因果。
"""
import html
import re
import secrets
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
MAX_TABLE_ROWS = 28
MAX_DOSE_LOG_ROWS = 80
LATE_AFTER = timedelta(minutes=30)
STATUS_LABELS = {"taken": "已服藥", "late": "延遲服藥", "missed": "漏服",
                 "skipped": "略過", "scheduled": "未回報"}
TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{30,80}")
TAKEN_STATUSES = {"taken", "late"}


# =========================================================
# 連結
# =========================================================

def create_link(cursor, patient_id, created_by=None, days=DEFAULT_DAYS, hours=LINK_HOURS):
    token = secrets.token_urlsafe(32)
    cursor.execute("DELETE FROM health_timeline_links WHERE expires_at < now()")
    cursor.execute(
        """INSERT INTO health_timeline_links (token_hash, patient_id, created_by, days, expires_at)
           VALUES (%s,%s,%s,%s, now() + %s * INTERVAL '1 hour')""",
        (hash_secret(token), patient_id, created_by, days, hours),
    )
    return token


def resolve_link(cursor, token):
    if not token or not TOKEN_RE.fullmatch(token):
        return None
    cursor.execute(
        """SELECT patient_id, days, created_at, expires_at FROM health_timeline_links
           WHERE token_hash=%s AND expires_at > now()""",
        (hash_secret(token),),
    )
    row = cursor.fetchone()
    if not row:
        return None
    return {"patient_id": row[0], "days": row[1], "created_at": row[2], "expires_at": row[3]}


# =========================================================
# 讀取資料
# =========================================================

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
                  COALESCE(m.medication_name, '未命名藥物')
           FROM medication_logs ml LEFT JOIN medications m ON m.id = ml.medication_id
           WHERE ml.patient_id=%s AND ml.scheduled_at >= %s AND ml.scheduled_at < %s
           ORDER BY ml.scheduled_at""",
        (patient_id, start, end),
    )
    doses = [{"scheduled_at": r[0], "taken_at": r[1], "status": r[2], "medication": r[3]}
             for r in cursor.fetchall()]

    cursor.execute(
        """SELECT occurred_at, report_type, severity, description FROM abnormal_reports
           WHERE patient_id=%s AND is_active=TRUE AND occurred_at >= %s AND occurred_at < %s
           ORDER BY occurred_at""",
        (patient_id, start, end),
    )
    symptoms = [{"at": r[0], "type": r[1] or "其他不舒服", "severity": r[2],
                 "description": r[3]} for r in cursor.fetchall()]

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
        events.setdefault(key, []).append(dose["medication"])
    return [{"at": at, "medications": sorted(set(meds))} for at, meds in sorted(events.items())]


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


def coverage(heart_buckets, start, end):
    total = int((end - start).total_seconds() // (BUCKET_MINUTES * 60)) or 1
    covered = sum(1 for at, _ in heart_buckets if start <= at < end)
    return min(covered / total, 1.0)


def build(data, start, end):
    heart = bucket(data["measurements"].get("heart_rate", []))
    events = dose_events(data["doses"])
    return {
        "name": data["name"],
        "start": start,
        "end": end,
        "heart": heart,
        "coverage": coverage(heart, start, end),
        "events": events,
        "rows": windows(events, data["measurements"], data["symptoms"]),
        "missed": [d for d in data["doses"] if dose_status(d) in {"missed", "skipped"}],
        "unreported": [d for d in data["doses"] if d["status"] in {None, "scheduled"}
                       and d["scheduled_at"] < end],
        "symptoms": data["symptoms"],
        "doses": data["doses"],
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


def _n(value, digits=0, suffix=""):
    if value is None:
        return '<span class="na">無資料</span>'
    return f"{value:.{digits}f}{suffix}"


def chart(report, width=1000, height=210):
    start, end = report["start"], report["end"]
    left, right, top, bottom = 38, 8, 18, 26
    span = (end - start).total_seconds()
    values = [v for _, v in report["heart"]]
    low = min(values + [60]) // 10 * 10 - 10
    high = -(-max(values + [100]) // 10) * 10 + 10

    def x(at):
        return left + (at - start).total_seconds() / span * (width - left - right)

    def y(value):
        return top + (high - value) / (high - low) * (height - top - bottom)

    parts = [f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="心率與服藥時間">']
    for tick in range(int(low), int(high) + 1, 20):
        parts.append(f'<line x1="{left}" x2="{width-right}" y1="{y(tick):.1f}" y2="{y(tick):.1f}" class="grid"/>'
                     f'<text x="{left-4}" y="{y(tick)+3:.1f}" class="ylab">{tick}</text>')
    day = start.astimezone(TAIPEI_TZ).replace(hour=0, minute=0, second=0, microsecond=0)
    while day < end:
        if day >= start:
            parts.append(f'<line x1="{x(day):.1f}" x2="{x(day):.1f}" y1="{top}" y2="{height-bottom}" class="day"/>')
        label_at = max(day, start)
        parts.append(f'<text x="{x(label_at)+3:.1f}" y="{height-8}" class="xlab">{_t(day, "%m/%d")}</text>')
        day += timedelta(days=1)
    for event in report["events"]:
        parts.append(f'<line x1="{x(event["at"]):.1f}" x2="{x(event["at"]):.1f}" y1="{top}" '
                     f'y2="{height-bottom}" class="dose"/>')
    segment, previous = [], None
    for at, value in report["heart"]:
        if previous and at - previous > timedelta(minutes=30) and segment:
            parts.append(f'<polyline points="{" ".join(segment)}" class="hr"/>')
            segment = []
        segment.append(f"{x(at):.1f},{y(value):.1f}")
        previous = at
    if segment:
        parts.append(f'<polyline points="{" ".join(segment)}" class="hr"/>')
    for symptom in report["symptoms"]:
        sx = x(symptom["at"])
        parts.append(f'<path d="M{sx-5:.1f},{top-12} L{sx+5:.1f},{top-12} L{sx:.1f},{top-3} Z" class="sym">'
                     f'<title>{_e(_t(symptom["at"]))} {_e(symptom["type"])}</title></path>')
    parts.append("</svg>")
    return "".join(parts)


STYLE = """
@page { size: A4; margin: 10mm; }
* { box-sizing: border-box; }
body { font-family: "Noto Sans TC","PingFang TC","Microsoft JhengHei",sans-serif; color:#1b1b1b;
       margin: 0 auto; max-width: 1000px; padding: 12px; font-size: 12px; line-height: 1.4; }
h1 { font-size: 18px; margin: 0 0 2px; } h2 { font-size: 13px; margin: 10px 0 4px; }
.meta { color:#555; margin-bottom: 6px; }
.note { border:1px solid #d9c27a; background:#fff9e6; padding:5px 8px; font-size:11px; }
.legend span { margin-right: 14px; } .k { display:inline-block; width:14px; height:3px; vertical-align:middle; }
svg { width:100%; height:auto; display:block; }
.grid { stroke:#e6e6e6; } .day { stroke:#bbb; stroke-dasharray:2 3; }
.dose { stroke:#3d7fd9; stroke-width:1; opacity:.55; } .hr { fill:none; stroke:#c0392b; stroke-width:1.2; }
.sym { fill:#e67e22; } .ylab { font-size:9px; text-anchor:end; fill:#666; } .xlab { font-size:10px; fill:#444; }
table { border-collapse: collapse; width:100%; font-size:11px; }
th, td { border:1px solid #ccc; padding:2px 4px; text-align:left; vertical-align:top; }
th { background:#f2f2f2; } .na { color:#999; }
.st-missed, .st-skipped { color:#b3261e; font-weight:bold; } .st-late { color:#a15c00; }
tr { break-inside: avoid; }
.cols { display:flex; gap:12px; } .cols > div { flex:1; }
@media print { body { padding:0; } .noprint { display:none; } }
"""


def render(report, generated_at=None):
    generated_at = generated_at or datetime.now(timezone.utc)
    rows = list(reversed(report["rows"]))
    shown = rows[:MAX_TABLE_ROWS]
    out = [
        "<!doctype html><html lang='zh-Hant'><head><meta charset='utf-8'>",
        "<meta name='viewport' content='width=device-width, initial-scale=1'>",
        "<meta name='robots' content='noindex,nofollow'>",
        f"<title>就診時間線｜{_e(report['name'])}</title><style>{STYLE}</style></head><body>",
        f"<h1>服藥與身體數據時間線：{_e(report['name'])}</h1>",
        f"<div class='meta'>期間 {_e(_t(report['start'], '%Y/%m/%d %H:%M'))} – "
        f"{_e(_t(report['end'], '%Y/%m/%d %H:%M'))}｜產生 {_e(_t(generated_at, '%Y/%m/%d %H:%M'))}"
        f"｜心率資料涵蓋 {report['coverage']*100:.0f}% 的時段｜血氧 {report['spo2_count']} 筆</div>",
        "<div class='note'>服藥時間是照護者在 LINE 回報的時間，可能晚於實際吞服。"
        "心率、血氧來自消費型穿戴裝置，不是醫療器材，且未配戴時段沒有資料（圖中斷開處）。"
        "本表只呈現時間上的先後，不代表藥物與症狀之間有因果關係，也不判斷數值是否異常。</div>",
        "<h2>心率（每 5 分鐘平均）與事件</h2>",
        "<div class='legend'><span><i class='k' style='background:#c0392b'></i> 心率 bpm</span>"
        "<span><i class='k' style='background:#3d7fd9'></i> 服藥回報</span>"
        "<span style='color:#e67e22'>▼ 不舒服回報</span></div>",
        chart(report),
        f"<h2>每次服藥前 1 小時與後 4 小時（最近 {len(shown)} 次"
        f"{'，共 ' + str(len(rows)) + ' 次' if len(rows) > len(shown) else ''}）</h2>",
        "<table><tr><th>服藥回報</th><th>藥物</th><th>前 1 小時心率平均</th>"
        "<th>後 4 小時心率 平均（最低–最高）</th><th>後 4 小時血氧最低</th>"
        "<th>後 4 小時內不舒服回報</th><th>前後血壓</th></tr>",
    ]
    for row in shown:
        hr_after = (_n(row["hr_after"]) if row["hr_after"] is None else
                    f"{row['hr_after']:.0f}（{row['hr_after_min']:.0f}–{row['hr_after_max']:.0f}）")
        symptoms = "；".join(f"{_t(s['at'], '%H:%M')} {s['type']}" for s in row["symptoms"])
        pressures = "；".join(
            f"{_t(p['at'], '%H:%M')} {p['systolic']:.0f}/{p['diastolic']:.0f}" if p["diastolic"] is not None
            else f"{_t(p['at'], '%H:%M')} {p['systolic']:.0f}/?" for p in row["pressures"])
        out.append(
            f"<tr><td>{_e(_t(row['at']))}</td><td>{_e('、'.join(row['medications']))}</td>"
            f"<td>{_n(row['hr_before'])}</td><td>{hr_after}</td>"
            f"<td>{_n(row['spo2_after_min'], 0, '%')}</td>"
            f"<td>{_e(symptoms) or '—'}</td><td>{_e(pressures) or '—'}</td></tr>")
    if not shown:
        out.append("<tr><td colspan='7' class='na'>這段期間沒有已回報的服藥紀錄。</td></tr>")
    out.append("</table>")

    doses = sorted(report["doses"], key=lambda d: d["scheduled_at"], reverse=True)
    out.append(f"<h2>服藥紀錄（{len(doses)} 筆"
               f"{'，顯示最近 ' + str(MAX_DOSE_LOG_ROWS) + ' 筆' if len(doses) > MAX_DOSE_LOG_ROWS else ''}）</h2>"
               "<table><tr><th>預定時間</th><th>藥物</th><th>狀態</th><th>回報時間</th></tr>")
    for dose in doses[:MAX_DOSE_LOG_ROWS]:
        status = dose_status(dose)
        out.append(f"<tr><td>{_e(_t(dose['scheduled_at']))}</td><td>{_e(dose['medication'])}</td>"
                   f"<td class='st-{_e(status)}'>{_e(STATUS_LABELS.get(status, status))}</td>"
                   f"<td>{_e(_t(dose['taken_at'])) if dose['taken_at'] else '—'}</td></tr>")
    if not doses:
        out.append("<tr><td colspan='4' class='na'>這段期間沒有服藥排程或回報紀錄。</td></tr>")
    out.append("</table><div class='cols'><div>")

    out.append(f"<h2>不舒服回報（{len(report['symptoms'])} 筆）</h2><table><tr><th>時間</th><th>類型</th><th>說明</th></tr>")
    for symptom in report["symptoms"][-15:]:
        out.append(f"<tr><td>{_e(_t(symptom['at']))}</td><td>{_e(symptom['type'])}</td>"
                   f"<td>{_e((symptom['description'] or '')[:60])}</td></tr>")
    if not report["symptoms"]:
        out.append("<tr><td colspan='3' class='na'>無</td></tr>")
    out.append("</table></div><div>")

    out.append("<h2>血壓／血糖（血壓計、血糖機同步到健康 App）</h2><table><tr><th>時間</th><th>項目</th><th>數值</th></tr>")
    entries = [(p["at"], "血壓", f"{p['systolic']:.0f}/{p['diastolic']:.0f} mmHg"
                + (f"，脈搏 {p['pulse']:.0f}" if p["pulse"] is not None else ""))
               for p in report["pressures"] if p["diastolic"] is not None]
    entries += [(at, "血糖", f"{value:.0f} mg/dL") for at, value, _ in report["glucose"]]
    entries.sort()
    for at, label, text in entries[-15:]:
        out.append(f"<tr><td>{_e(_t(at))}</td><td>{label}</td><td>{_e(text)}</td></tr>")
    if not entries:
        out.append("<tr><td colspan='3' class='na'>無</td></tr>")
    out.append("</table>")
    out.append(f"<h2>服藥回報狀況</h2><div>已回報服藥 {len(report['events'])} 次；"
               f"漏服／略過 {len(report['missed'])} 筆；未回報 {len(report['unreported'])} 筆。</div>")
    out.append("</div></div>")
    out.append("<p class='noprint meta'>要存成 PDF：用瀏覽器的「分享 → 列印」或「列印 → 另存為 PDF」。"
               "此連結 24 小時內有效，請只提供給看診醫師。</p></body></html>")
    return "".join(out)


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


def register_timeline(app, get_db_connection, refresh=None):
    """refresh(patient_id)：開啟頁面前先向 Google Health 同步，失敗不影響顯示。"""

    @app.route("/health/timeline/<token>", methods=["GET"])
    def health_timeline(token):
        if refresh and TOKEN_RE.fullmatch(token or ""):
            connection = get_db_connection()
            try:
                with connection:
                    with connection.cursor() as cursor:
                        link = resolve_link(cursor, token)
            finally:
                connection.close()
            if link:
                try:
                    refresh(link["patient_id"])
                except Exception:
                    app.logger.warning("Health timeline refresh failed")
        connection = get_db_connection()
        try:
            with connection:
                with connection.cursor() as cursor:
                    link = resolve_link(cursor, token)
                    if not link:
                        return page("<p>連結已失效或不存在，請回 LINE 重新匯出。</p>", 404)
                    end = datetime.now(timezone.utc)
                    start = end - timedelta(days=link["days"])
                    data = load(cursor, link["patient_id"], start, end)
            return page(render(build(data, start, end), end))
        except Exception:
            app.logger.error("Health timeline render failed")
            return page("<p>時間線產生失敗，請稍後再試。</p>", 500)
        finally:
            connection.close()
