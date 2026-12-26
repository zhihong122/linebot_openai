"""看護問藥（聊天室）：各語言的固定文字，以及回答的排版。

回答先用中文查仿單，再翻成看護的語言，最後一定附中文原文，家屬或藥師才能核對。
"""
import re

EXPIRE_MINUTES = 60
STEP = "waiting_caregiver_rag_question"

# 印尼文、越南文是機器翻譯，尚未經母語者校對。
TEXT = {
    "en": {
        "prompt": "Medicine: {drug}\nPatient: {patient}\n\nType your question in English. For example:\n・What is this medicine for?\n・What are the side effects?\n・Can it be taken with other medicines?\n\nAnswers come from the official Taiwan medicine leaflet.",
        "ask": "Ask about: {drug}", "other": "Another medicine", "end": "End questions", "ended": "Questions ended.",
        "changed": "The selected patient has changed. Please choose the medicine again.",
        "retry": "Could not understand the question. Please write it again in a short sentence.",
        "nodrug": "The leaflet for this medicine could not be confirmed. Please ask a pharmacist or doctor.",
        "busy": "Too many questions right now. Please try again in a moment.",
        "off": "Medicine questions are not available right now.",
        "failed": "Something went wrong. Please try again, or ask a pharmacist.",
        "untranslated": "This answer could not be translated safely. Please show the Chinese text to the family or a pharmacist.",
        "warning": "This is an AI answer and translation and may be wrong. Do not stop the medicine or change the dose yourself. Ask a doctor or pharmacist.",
        "chinese": "Chinese text (for the family or pharmacist)",
    },
    "id": {
        "prompt": "Obat: {drug}\nPasien: {patient}\n\nTulis pertanyaan Anda dalam bahasa Indonesia. Contoh:\n・Obat ini untuk apa?\n・Apa efek sampingnya?\n・Boleh diminum bersama obat lain?\n\nJawaban diambil dari brosur obat resmi Taiwan.",
        "ask": "Tanya tentang: {drug}", "other": "Obat lain", "end": "Selesai bertanya", "ended": "Tanya jawab selesai.",
        "changed": "Pasien yang dipilih sudah berubah. Silakan pilih obatnya lagi.",
        "retry": "Pertanyaan belum bisa dipahami. Tulis lagi dengan kalimat pendek.",
        "nodrug": "Brosur obat ini tidak bisa dipastikan. Tanyakan kepada apoteker atau dokter.",
        "busy": "Sedang banyak pertanyaan. Coba lagi sebentar lagi.",
        "off": "Tanya obat belum tersedia saat ini.",
        "failed": "Terjadi kesalahan. Coba lagi, atau tanyakan kepada apoteker.",
        "untranslated": "Jawaban ini tidak bisa diterjemahkan dengan aman. Tunjukkan teks Mandarin ini kepada keluarga atau apoteker.",
        "warning": "Jawaban dan terjemahan ini dibuat oleh AI dan bisa salah. Jangan menghentikan obat atau mengubah dosis sendiri. Tanyakan kepada dokter atau apoteker.",
        "chinese": "Teks Mandarin (untuk keluarga atau apoteker)",
    },
    "vi": {
        "prompt": "Thuốc: {drug}\nBệnh nhân: {patient}\n\nHãy nhập câu hỏi bằng tiếng Việt. Ví dụ:\n・Thuốc này để trị gì?\n・Có tác dụng phụ nào?\n・Có uống cùng thuốc khác được không?\n\nCâu trả lời lấy từ tờ hướng dẫn thuốc chính thức của Đài Loan.",
        "ask": "Hỏi về: {drug}", "other": "Thuốc khác", "end": "Kết thúc hỏi", "ended": "Đã kết thúc hỏi đáp.",
        "changed": "Bệnh nhân được chọn đã thay đổi. Vui lòng chọn lại thuốc.",
        "retry": "Chưa hiểu câu hỏi. Vui lòng viết lại bằng một câu ngắn.",
        "nodrug": "Không xác nhận được tờ hướng dẫn của thuốc này. Hãy hỏi dược sĩ hoặc bác sĩ.",
        "busy": "Hiện có nhiều câu hỏi. Vui lòng thử lại sau ít phút.",
        "off": "Hiện chưa dùng được chức năng hỏi thuốc.",
        "failed": "Có lỗi xảy ra. Hãy thử lại hoặc hỏi dược sĩ.",
        "untranslated": "Không thể dịch câu trả lời này một cách an toàn. Hãy đưa phần tiếng Trung cho gia đình hoặc dược sĩ xem.",
        "warning": "Câu trả lời và bản dịch do AI tạo, có thể sai. Đừng tự ngừng thuốc hoặc đổi liều. Hãy hỏi bác sĩ hoặc dược sĩ.",
        "chinese": "Tiếng Trung (cho gia đình hoặc dược sĩ)",
    },
    "zh": {
        "prompt": "藥物：{drug}\n患者：{patient}\n\n請直接輸入問題，例如：\n・這個藥是治療什麼？\n・有哪些副作用？\n・可以和其他藥一起吃嗎？\n\n回答以政府藥品仿單為準。",
        "ask": "我想問這顆藥：{drug}", "other": "問其他藥", "end": "結束問答", "ended": "問藥已結束。",
        "changed": "目前選擇的患者已變更，請重新選藥。",
        "retry": "看不懂這個問題，請用簡短的句子再寫一次。",
        "nodrug": "無法確認這顆藥對應的仿單，請詢問藥師或醫師。",
        "busy": "目前提問較多，請稍後再試。",
        "off": "問藥功能目前無法使用。",
        "failed": "處理時發生問題，請再試一次，或詢問藥師。",
    },
}


def text(language, key, **values):
    return TEXT.get(language, TEXT["en"])[key].format(**values)


def is_chinese(question):
    return bool(re.search(r"[\u4e00-\u9fff]", question))


def body_of(answer):
    """去掉後面附加的資料來源和中文警語，只留要翻譯的內容。"""
    return re.split(r"\n\n(?:資料來源：|⚠️)", answer, maxsplit=1)[0].strip()


def compose(language, answer, translated, question=None):
    """外文在前，中文原文在後；沒有可靠譯文時只給中文並說明。"""
    if language == "zh":
        return answer
    source = (f"問題：{question}\n\n" if question else "") + answer
    head = f"{translated}\n\n⚠️ {text(language, 'warning')}" if translated else f"⚠️ {text(language, 'untranslated')}"
    return f"{head}\n\n────────\n{text(language, 'chinese')}\n\n{source}"
