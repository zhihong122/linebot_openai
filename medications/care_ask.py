"""看護問藥（聊天室）：判斷提問的語言、各語言的固定文字，以及回答的排版。

看護用什麼語言問，就只用那種語言回答。中文提問顯示中文回答；其他語言逐句翻譯，
沒通過檢查的句子換成同一種語言的「這點請問藥師」，不顯示看不懂的中文。
"""
import re

EXPIRE_MINUTES = 60
STEP = "waiting_caregiver_rag_question"

# 印尼文、越南文是機器翻譯，尚未經母語者校對。
TEXT = {
    "en": {
        "prompt": "Medicine: {drug}\nPatient: {patient}\n\nType your question in your own language. For example:\n・What is this medicine for?\n・What are the side effects?\n・Can it be taken with other medicines?\n\nAnswers come from the official Taiwan medicine leaflet.",
        "ask": "Ask about: {drug}", "other": "Another medicine", "end": "End questions", "ended": "Questions ended.",
        "changed": "The selected patient has changed. Please choose the medicine again.",
        "nodrug": "The leaflet for this medicine could not be confirmed. Please ask a pharmacist or doctor.",
        "busy": "Too many questions right now. Please try again in a moment.",
        "off": "Medicine questions are not available right now.",
        "failed": "Something went wrong. Please try again, or ask a pharmacist.",
        "pharmacist": "Please ask a pharmacist about this point.",
        "untranslated": "The answer could not be translated safely. Please ask a pharmacist or doctor.",
        "warning": "This is an AI answer and translation and may be wrong. Do not stop the medicine or change the dose yourself. Ask a doctor or pharmacist.",
        "source": "Source: official Taiwan medicine leaflet", "this": "this medicine",
    },
    "id": {
        "prompt": "Obat: {drug}\nPasien: {patient}\n\nTulis pertanyaan Anda dalam bahasa Anda sendiri. Contoh:\n・Obat ini untuk apa?\n・Apa efek sampingnya?\n・Boleh diminum bersama obat lain?\n\nJawaban diambil dari brosur obat resmi Taiwan.",
        "ask": "Tanya tentang: {drug}", "other": "Obat lain", "end": "Selesai bertanya", "ended": "Tanya jawab selesai.",
        "changed": "Pasien yang dipilih sudah berubah. Silakan pilih obatnya lagi.",
        "nodrug": "Brosur obat ini tidak bisa dipastikan. Tanyakan kepada apoteker atau dokter.",
        "busy": "Sedang banyak pertanyaan. Coba lagi sebentar lagi.",
        "off": "Tanya obat belum tersedia saat ini.",
        "failed": "Terjadi kesalahan. Coba lagi, atau tanyakan kepada apoteker.",
        "pharmacist": "Untuk hal ini, tanyakan kepada apoteker.",
        "untranslated": "Jawaban tidak bisa diterjemahkan dengan aman. Tanyakan kepada apoteker atau dokter.",
        "warning": "Jawaban dan terjemahan ini dibuat oleh AI dan bisa salah. Jangan menghentikan obat atau mengubah dosis sendiri. Tanyakan kepada dokter atau apoteker.",
        "source": "Sumber: brosur obat resmi Taiwan", "this": "obat ini",
    },
    "vi": {
        "prompt": "Thuốc: {drug}\nBệnh nhân: {patient}\n\nHãy nhập câu hỏi bằng ngôn ngữ của bạn. Ví dụ:\n・Thuốc này để trị gì?\n・Có tác dụng phụ nào?\n・Có uống cùng thuốc khác được không?\n\nCâu trả lời lấy từ tờ hướng dẫn thuốc chính thức của Đài Loan.",
        "ask": "Hỏi về: {drug}", "other": "Thuốc khác", "end": "Kết thúc hỏi", "ended": "Đã kết thúc hỏi đáp.",
        "changed": "Bệnh nhân được chọn đã thay đổi. Vui lòng chọn lại thuốc.",
        "nodrug": "Không xác nhận được tờ hướng dẫn của thuốc này. Hãy hỏi dược sĩ hoặc bác sĩ.",
        "busy": "Hiện có nhiều câu hỏi. Vui lòng thử lại sau ít phút.",
        "off": "Hiện chưa dùng được chức năng hỏi thuốc.",
        "failed": "Có lỗi xảy ra. Hãy thử lại hoặc hỏi dược sĩ.",
        "pharmacist": "Điểm này xin hỏi dược sĩ.",
        "untranslated": "Không thể dịch câu trả lời một cách an toàn. Hãy hỏi dược sĩ hoặc bác sĩ.",
        "warning": "Câu trả lời và bản dịch do AI tạo, có thể sai. Đừng tự ngừng thuốc hoặc đổi liều. Hãy hỏi bác sĩ hoặc dược sĩ.",
        "source": "Nguồn: tờ hướng dẫn thuốc chính thức của Đài Loan", "this": "thuốc này",
    },
    "zh": {
        "prompt": "藥物：{drug}\n患者：{patient}\n\n請直接輸入問題，例如：\n・這個藥是治療什麼？\n・有哪些副作用？\n・可以和其他藥一起吃嗎？\n\n回答以政府藥品仿單為準。",
        "ask": "我想問這顆藥：{drug}", "other": "問其他藥", "end": "結束問答", "ended": "問藥已結束。",
        "changed": "目前選擇的患者已變更，請重新選藥。",
        "nodrug": "無法確認這顆藥對應的仿單，請詢問藥師或醫師。",
        "busy": "目前提問較多，請稍後再試。",
        "off": "問藥功能目前無法使用。",
        "failed": "處理時發生問題，請再試一次，或詢問藥師。",
    },
}


# 頁面沒有泰文和他加祿文，但看護可以用這兩種語言提問。機器翻譯，尚未經母語者校對。
TEXT["th"] = {
    "other": "ยาอื่น", "end": "จบการถาม", "ended": "จบการถามตอบแล้ว",
    "changed": "ผู้ป่วยที่เลือกเปลี่ยนไปแล้ว กรุณาเลือกยาอีกครั้ง",
    "nodrug": "ไม่สามารถยืนยันเอกสารกำกับยานี้ได้ กรุณาถามเภสัชกรหรือแพทย์",
    "busy": "ขณะนี้มีคำถามจำนวนมาก กรุณาลองใหม่อีกครั้ง",
    "off": "ขณะนี้ยังใช้การถามเรื่องยาไม่ได้",
    "failed": "เกิดข้อผิดพลาด กรุณาลองใหม่ หรือถามเภสัชกร",
    "pharmacist": "เรื่องนี้กรุณาถามเภสัชกร",
    "untranslated": "ไม่สามารถแปลคำตอบได้อย่างปลอดภัย กรุณาถามเภสัชกรหรือแพทย์",
    "warning": "คำตอบและคำแปลนี้สร้างโดย AI และอาจผิดพลาด ห้ามหยุดยาหรือเปลี่ยนขนาดยาเอง กรุณาถามแพทย์หรือเภสัชกร",
    "source": "ที่มา: เอกสารกำกับยาอย่างเป็นทางการของไต้หวัน", "this": "ยานี้",
}
TEXT["tl"] = {
    "other": "Ibang gamot", "end": "Tapos na", "ended": "Tapos na ang pagtatanong.",
    "changed": "Nagbago ang napiling pasyente. Piliin muli ang gamot.",
    "nodrug": "Hindi makumpirma ang leaflet ng gamot na ito. Magtanong sa parmasyutiko o doktor.",
    "busy": "Maraming tanong ngayon. Subukan muli mamaya.",
    "off": "Hindi pa magagamit ang pagtatanong tungkol sa gamot.",
    "failed": "May nangyaring problema. Subukan muli, o magtanong sa parmasyutiko.",
    "pharmacist": "Itanong po ito sa parmasyutiko.",
    "untranslated": "Hindi ligtas na maisalin ang sagot. Magtanong sa parmasyutiko o doktor.",
    "warning": "Gawa ng AI ang sagot at salin na ito at maaaring mali. Huwag itigil ang gamot o baguhin ang dosis nang mag-isa. Magtanong sa doktor o parmasyutiko.",
    "source": "Pinagmulan: opisyal na leaflet ng gamot sa Taiwan", "this": "gamot na ito",
}

# 拉丁字母的語言靠常用虛詞分辨，不看藥名。
WORDS = {
    "en": "what is are the can could does do this that how when should with and for of he she it to take medicine side effects if not my your be will at before after food eat drink".split(),
    "id": "apa apakah obat ini itu boleh bisa berapa dan yang untuk dengan minum diminum efek samping tidak kapan bagaimana sebelum sesudah setelah makan kalau jika saya dia nenek kakek hari kali ada harus kenapa sakit".split(),
    "vi": "thuoc nay uong co khong tac dung phu duoc bao nhieu lan ngay khi nao ba ong va cho bi truoc sau an voi la gi".split(),
    "tl": "ano ang gamot ito ba pwede puwede po ng sa mga paano kailan ilan beses uminom inumin bawal ako siya lola lolo kung para hindi may bago pagkatapos kumain".split(),
}
_VIETNAMESE = re.compile(r"[ăâđêôơưạảấầẩẫậắằẳẵặẹẻẽếềểễệỉịọỏốồổỗộớờởỡợụủứừửữựỳỵỷỹ]", re.I)


def text(language, key, **values):
    return (TEXT.get(language, {}).get(key) or TEXT["en"][key]).format(**values)


def is_chinese(question):
    return bool(re.search(r"[\u4e00-\u9fff]", question))


def votes(question):
    words = re.findall(r"[^\W\d_]+", question.lower())
    return {language: sum(word in known for word in words) for language, known in WORDS.items()}


def detect(question, remembered="en"):
    """提問用的語言。看不出來（只有藥名、「OK」、數字）時沿用上一次的語言。

    句子裡只有藥名是中文時，仍算外文，例如「脈優錠 boleh diminum malam?」。
    """
    if re.search(r"[\u0e00-\u0e7f]", question):
        return "th"
    if _VIETNAMESE.search(question):
        return "vi"
    counts = votes(question)
    best = max(counts.values())
    if is_chinese(question) and best < 2:
        return "zh"
    if not best:
        return remembered
    top = [language for language, count in counts.items() if count == best]
    return remembered if remembered in top else top[0]


def body_of(answer):
    """去掉後面附加的資料來源和中文警語，只留要翻譯的內容。"""
    return re.split(r"\n\n(?:RAG 處理耗時：|資料來源：|⚠️)", answer, maxsplit=1)[0].strip()


def compose(language, translated, sources=()):
    """只有提問的語言，不附中文。沒有任何一句翻譯可用時，直接請看護問藥師。"""
    if not translated:
        return text(language, "untranslated")
    licenses = "、".join(dict.fromkeys(filter(None, (item.get("license_number") for item in sources))))
    source = text(language, "source") + (f" ({licenses})" if licenses else "")
    return f"{translated}\n\n{source}\n\n⚠️ {text(language, 'warning')}"
