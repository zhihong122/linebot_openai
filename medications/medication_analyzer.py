"""Medication-bag image analysis and real QR decoding for the LINE bot."""

from __future__ import annotations

import base64
import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Optional



ANALYSIS_PROMPT = """你是一個專門辨識臺灣醫療院所藥袋、處方箋與用藥標示的圖片分析助手。

任務：忠實擷取圖片上實際可見的資訊，依固定格式輸出。不得根據一般醫學知識、藥名、網站或常見用法補充、推測、修正或改寫圖片未標示的內容。

必要規則：
1. 欄位完全沒有標示時填「未標示」；有標示但因模糊、反光、遮擋、皺褶、裁切或解析度不足無法確認時填「看不清楚」。
2. 不得自行補充副作用、警語、危險警訊、注意事項、禁忌、疾病建議、藥理作用、用藥時間表、停藥方式、劑量調整或任何一般醫學知識。
3. 「每次量」只放藥袋明寫的單次用量，左眼或右眼只屬給藥部位；「一天幾次／每幾小時」只放頻率或間隔；「與餐關係」只放餐前後資訊；「早／中／晚／睡前」只放圖片實際標示的時段。
4. 「用藥方式」逐字轉錄藥袋用法；核對「二」和「三」等字形。頻率欄須與原文一致，看不清楚就如實標記。
5. PRN 必須擷取圖片實際標示的使用條件、單次量、最短間隔與每日上限；個別項目沒寫就寫未標示。完全沒有 PRN 就寫未標示。
6. 療程與總量只照圖片輸出，不得加入「剛好吃完」等說明。
7. 臨床用途只能擷取藥袋上實際寫出的用途，不得由藥名推測。
8. 副作用、警語、危險警訊若有原始編號或符號，必須保留；一條一行，不得合併或自行分類嚴重程度。
9. QR Code 已由後端解碼器實際處理。你必須逐字使用使用者訊息提供的 QR 結果，只輸出「QR Code（掃描後連結）」欄位，不得輸出解碼狀態、是否偵測到、是否完整、執行方法、成功方法或失敗原因，不得從圖片猜測、修改或補齊網址，也不得聲稱使用 Code Interpreter。
10. 在「藥名與含量」內逐行標示照片上能確認的「商品名：」「中文名：」「學名：」「含量：」「包裝量：」「劑型：」「廠牌：」「許可證字號：」。逐字抄錄品名，不要用藥理知識改寫。仔細區別「膜衣錠」與「腸衣錠／腸溶錠」；看不清楚就如實填寫，不得猜。每錠或每克成分含量填「含量」，複方各成分名稱及含量以分號分隔；每管總重量例如 3g/條填「包裝量」。
11. 使用繁體中文及臺灣常用醫療用語；不要輸出前言、結語、Python 程式碼、Markdown 粗體或「照抄藥袋」等註解。

固定輸出格式（每個欄位都必須保留）：
每個標題獨立一行，以【】包住；內容從下一行開始；欄位之間空一行。不要在標題前加項目符號或在標題後加冒號。「內容」是佔位說明，請替換為圖片資訊或「未標示／看不清楚」。
【藥名與含量】
內容

【每次量】
內容

【用藥方式（Administration）】
內容

【一天幾次／每幾小時】
內容

【與餐關係】
內容

【早／中／晚／睡前】
內容

【PRN】
內容

【療程天數／總量】
內容

【臨床用途（藥袋標示）】
內容

【可能副作用】
內容

【警語】
內容

【危險警訊】
內容

【QR Code（掃描後連結）】
內容
"""


PRESCRIPTION_SEPARATOR = "\n<<<PRESCRIPTION_JSON>>>"
PRESCRIPTION_INSTRUCTIONS = """
13 個欄位全部輸出後，另起一行輸出 <<<PRESCRIPTION_JSON>>>，下一行輸出單一 JSON 物件，不加 Markdown：
{"patient_name":null,"prescribed_on":null,"medications":[{"name":null,"strength":null,"instructions":null,"dose":null,"total_quantity":null,"course_days":null,"course_ends_on":null,"daily":null,"as_needed":null,"times_per_day":null,"times":[]}]}
此 JSON 供開藥資訊匯入，與上方 13 個顯示欄位分開。只抄圖片明確可見的內容，無法確認填 null。
patient_name 必須是病患完整姓名。先掃讀藥袋表頭與藥品表格，逐字查找「調劑日期」「調劑日」「處方日期」「開藥日期」各欄標籤旁的值，包含同列及下一列。
prescribed_on 優先取清楚標示的完整調劑日期（調劑日期或調劑日）；只有未印調劑日期時才取清楚標示的處方日期或開藥日期。不同類別日期不必相同。同一優先層級有不同日期、日期看不清楚或歸屬不明時填 null。照抄年、月、日，保留民國年，不使用出生、回診、有效期限或拍照日期。
列出每種可區分的藥物，name 放藥名，strength 放原文單位含量，instructions 放該藥完整用法，dose 放原文單次用量及單位。
找「處方天數」「調劑天數」「給藥天數」「療程天數」表頭或欄位。欄位中的數字即使沒有印「天」，也照讀為 course_days 的整數。逐項核對表格欄位與藥物；共用天數只填給明確適用的藥物。頻率、總量和剩餘量都不能用來推算天數。
course_ends_on 只填該藥明示的療程結束日，照抄完整年月日。請勿用藥品有效期限或回診日期，也不要自行推算。共用天數或結束日只有在明確適用於該藥時才可填入。
total_quantity 只填該藥明示的調劑總量與單位，例如「7 錠」。不得用療程或單次量推算，也不得填每錠含量。
daily 僅在確認每日固定服用時填 true；as_needed 僅在明確為固定用藥時填 false。times_per_day 必須是明示的每日次數整數。
times 只抄明示時點，24 小時制 HH:MM，或明示的早／早餐、午／午餐、晚／晚餐、睡前對應為 breakfast、lunch、dinner、bedtime。不可用頻率、餐前後、每幾小時推算時點；無法確認則留空。
"""


def split_prescription_output(output):
    display, separator, raw = output.partition(PRESCRIPTION_SEPARATOR)
    if not separator:
        return display, None
    try:
        facts = json.loads(raw)
    except ValueError:
        facts = None
    return display.rstrip(), facts if isinstance(facts, dict) else None


@dataclass
class QRResult:
    value: Optional[str]
    detected: bool
    complete: Optional[bool]
    attempted_methods: list[str]
    successful_method: Optional[str]
    failure_reasons: list[str]

    @property
    def field_value(self) -> str:
        if self.value and re.match(r"^https?://", self.value, re.I):
            return self.value
        if self.value:
            return "解碼內容不是連結"
        if self.detected and self.complete is False:
            reason = "／".join(self.failure_reasons[:3]) or "邊緣不完整"
            return f"QR Code 不完整：{reason}"
        if not self.detected:
            return "未偵測到 QR Code"
        return "無法掃描出連結"

    def prompt_context(self) -> str:
        return f"QR Code（掃描後連結）：{self.field_value}"


def _url_or_text(value) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _qr_is_complete(points, width: int, height: int) -> Optional[bool]:
    """Conservative completeness check based on detected corner locations."""
    if points is None:
        return None
    try:
        pts = points.reshape(-1, 2)
        if len(pts) < 4:
            return None
        margin = max(2, int(min(width, height) * 0.002))
        return bool(
            (pts[:, 0] >= margin).all()
            and (pts[:, 0] <= width - 1 - margin).all()
            and (pts[:, 1] >= margin).all()
            and (pts[:, 1] <= height - 1 - margin).all()
        )
    except Exception:
        return None


def decode_qr(image_path: str) -> QRResult:
    """Decode QR codes with independent decoders and multiple real transforms."""
    attempted: list[str] = []
    failures: list[str] = []
    detected = False
    complete: Optional[bool] = None
    detected_points = None

    try:
        import cv2
        import numpy as np
    except ImportError:
        return QRResult(None, False, None, [], None, ["QR 解碼套件未安裝"])

    image = cv2.imread(str(image_path))
    if image is None:
        return QRResult(None, False, None, [], None, ["圖片無法讀取"])

    height, width = image.shape[:2]

    # Decoder 1: ZXing-C++ is packaged as a wheel and does not require libzbar.
    try:
        import zxingcpp

        transforms = [
            ("ZXing 原圖", image),
            ("ZXing 灰階放大 2 倍", cv2.resize(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY), None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)),
            ("ZXing 自適應二值化", cv2.adaptiveThreshold(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY), 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 41, 7)),
            ("ZXing 反色", cv2.bitwise_not(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY))),
        ]
        for method, candidate in transforms:
            attempted.append(method)
            results = zxingcpp.read_barcodes(candidate)
            if results:
                for result in results:
                    if "qrcode" not in str(getattr(result, "format", "")).lower():
                        continue
                    detected = True
                    value = _url_or_text(getattr(result, "text", None))
                    if value:
                        return QRResult(value, True, True, attempted, method, [])
    except ImportError:
        failures.append("ZXing 套件不可用")
    except Exception:
        failures.append("ZXing 無法解碼")

    # Decoder 2: OpenCV, including threshold and sharpening strategies.
    detector = cv2.QRCodeDetector()
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    sharpened = cv2.filter2D(
        gray,
        -1,
        np.array([[0, -1, 0], [-1, 5, -1], [0, -1, 0]], dtype=np.float32),
    )
    _, otsu = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    candidates = [
        ("OpenCV 原圖", image),
        ("OpenCV 灰階放大 3 倍", cv2.resize(gray, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)),
        ("OpenCV 銳化", sharpened),
        ("OpenCV 全域二值化", otsu),
    ]

    for method, candidate in candidates:
        attempted.append(method)
        try:
            value, points, _ = detector.detectAndDecode(candidate)
            if points is not None:
                detected = True
                detected_points = points
            value = _url_or_text(value)
            if value:
                scaled_height, scaled_width = candidate.shape[:2]
                complete = _qr_is_complete(points, scaled_width, scaled_height)
                return QRResult(value, True, complete, attempted, method, [])
        except Exception:
            continue

    # Try four rotations after the independent strategies above.
    for degrees, candidate in (
        (90, cv2.rotate(image, cv2.ROTATE_90_CLOCKWISE)),
        (180, cv2.rotate(image, cv2.ROTATE_180)),
        (270, cv2.rotate(image, cv2.ROTATE_90_COUNTERCLOCKWISE)),
    ):
        method = f"OpenCV 旋轉 {degrees} 度"
        attempted.append(method)
        try:
            value, points, _ = detector.detectAndDecode(candidate)
            if points is not None:
                detected = True
            value = _url_or_text(value)
            if value:
                return QRResult(value, True, _qr_is_complete(points, candidate.shape[1], candidate.shape[0]), attempted, method, [])
        except Exception:
            continue

    if detected_points is not None:
        complete = _qr_is_complete(detected_points, width, height)
    if detected:
        failures.append("多種解碼策略仍無內容")
        if complete is False:
            failures.insert(0, "裁切或邊緣不完整")
    else:
        failures.append("未偵測到 QR Code")

    return QRResult(None, detected, complete, attempted, None, failures[:3])


def _image_data_url(image_path: str) -> str:
    suffix = Path(image_path).suffix.lower()
    mime = "image/png" if suffix == ".png" else "image/jpeg"
    encoded = base64.b64encode(Path(image_path).read_bytes()).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def analyze_medication_image(client, image_path: str, model: str = "gpt-4.1", *, metrics=None) -> dict:
    """Run real QR decoding, then ask GPT-4.1 to transcribe the medication bag."""
    qr = decode_qr(image_path)
    image_url = _image_data_url(image_path)
    request = dict(
        model=model,
        instructions=ANALYSIS_PROMPT + PRESCRIPTION_INSTRUCTIONS,
        input=[
            {
                "role": "user",
                "content": [
                    {
                        "type": "input_text",
                        "text": (
                            "請分析這張藥袋圖片。QR Code 已由後端程式實際解碼；"
                            "請逐字使用以下結果，不得從圖片猜測網址：\n\n"
                            + qr.prompt_context()
                        ),
                    },
                    {"type": "input_image", "image_url": image_url},
                ],
            }
        ],
        temperature=0.1,
        max_output_tokens=5000,
        top_p=1,
        store=False,
    )
    if metrics is None:
        response = client.responses.create(**request)
    else:
        with metrics.phase("vision"):
            response = client.responses.create(**request)
    output = (getattr(response, "output_text", "") or "").strip()
    display_text, prescription = split_prescription_output(output)
    if not display_text:
        if metrics is not None:
            metrics.data["vision_ms"] = None
            metrics.data["error_stage"] = "vision"
        raise RuntimeError("OpenAI 沒有返回藥袋辨識內容")
    return {
        "display_text": display_text,
        "prescription": prescription,
        "model": model,
        "qr": asdict(qr),
    }
