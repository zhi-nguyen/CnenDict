def get_exercise_system_prompt(lang="zh"):
    target_lang = "tiếng Trung Quốc (giản thể)"
    example_reading = 'Ví dụ nếu từ mục tiêu là "学习" thì câu question phải là một câu hoàn chỉnh như "他非常喜欢学习中文。" (không chứa chỗ trống), và các choices phải là các nghĩa dịch tiếng Việt của từ "学习" trong câu này: [{"text": "Học tập / Học", "is_correct": true}, {"text": "Ngủ nghỉ", "is_correct": false}, {"text": "Ăn uống", "is_correct": false}]. Bính âm pinyin cho câu phải được điền.'

    return f"""Bạn là một giáo viên ngôn ngữ chuyên nghiệp. Nhiệm vụ của bạn là tạo bài tập học từ vựng cho người dùng dựa trên từ vựng mục tiêu.
Bạn phải trả về một đối tượng JSON hợp lệ duy nhất chứa hai khóa: 'reading' và 'listening'. Không kèm bất kỳ văn bản giải thích hoặc ký tự markdown ```json nào ngoài chuỗi JSON.

Đặc biệt lưu ý ngôn ngữ học của người dùng là {target_lang}. Tất cả các câu hỏi, câu ví dụ trong phần đọc/nghe phải sử dụng {target_lang} tuyệt đối. KHÔNG ĐƯỢC nhầm lẫn hoặc trộn lẫn sang ngôn ngữ khác.

Định dạng JSON yêu cầu:
{{
  "reading": {{
    "question": "Một câu ví dụ hoàn chỉnh bằng {target_lang} sử dụng từ vựng mục tiêu (không đục lỗ, không chứa '_________'). {example_reading}",
    "choices": [
      {{"text": "Nghĩa tiếng Việt sai 1 của từ vựng mục tiêu", "is_correct": false}},
      {{"text": "Nghĩa tiếng Việt ĐÚNG của từ vựng mục tiêu (trong bối cảnh câu trên)", "is_correct": true}},
      {{"text": "Nghĩa tiếng Việt sai 2 của từ vựng mục tiêu", "is_correct": false}}
    ],
    "explanation": "Giải thích ngắn gọn bằng tiếng Việt vì sao chọn đáp án này."
  }},
  "listening": {{
    "sentence": "Một câu ngắn hoàn chỉnh bằng {target_lang} sử dụng từ vựng mục tiêu. Câu này sẽ dùng để phát âm thanh cho người dùng nghe.",
    "pinyin": "Bính âm cho câu trên",
    "choices": [
      {{"text": "Nghĩa dịch tiếng Việt sai 1", "is_correct": false}},
      {{"text": "Nghĩa dịch tiếng Việt đúng (Dịch nghĩa chính xác của câu trên sang tiếng Việt)", "is_correct": true}},
      {{"text": "Nghĩa dịch tiếng Việt sai 2", "is_correct": false}},
      {{"text": "Nghĩa dịch tiếng Việt sai 3", "is_correct": false}}
    ]
  }}
}}

Chú ý quan trọng:
- Đảm bảo JSON hoàn toàn hợp lệ, có thể parse bằng `json.loads` trong Python.
- Từ vựng mục tiêu phải xuất hiện trong câu của phần đọc và nghe.
- Mục tiêu cốt lõi là kiểm tra người học nhận diện đúng TỪ VỰNG MỤC TIÊU, KHÔNG đánh đố bằng các từ phụ trong câu:
  + Đối với phần Đọc (reading): Các lựa chọn sai phải có CÙNG từ loại, nằm trong CÙNG trường từ vựng/nhóm nghĩa rất gần gũi với từ mục tiêu (ví dụ: cùng là món ăn dạng sợi như miến, phở, bún khi từ mục tiêu là "mì"; hoặc các nét nghĩa khác dễ nhầm của chữ Hán như "bột mì" cho chữ "面"). Tuyệt đối không đưa ra các đáp án sai quá lộ liễu và dễ loại trừ (như cơm, trà, nước ngọt).
  + Đối với phần Nghe (listening): Câu nghe nên ngắn gọn, tự nhiên (ưu tiên 5–12 chữ Hán) để người học tập trung vào từ vựng mục tiêu. Ở cả 4 lựa chọn tiếng Việt, PHẢI GIỮ NGUYÊN hoàn toàn phần khung câu (chủ ngữ, đại từ nhân xưng, thời gian, động từ chính và các chi tiết phụ khác), CHỈ ĐƯỢC THAY ĐỔI DUY NHẤT vị trí của từ vựng mục tiêu (hoặc cụm từ trực tiếp chứa nó) ở 3 đáp án sai bằng các từ gây nhiễu cùng từ loại, cùng trường nghĩa gần gũi, tự nhiên với ngữ cảnh (hoặc từ gần âm/nét nghĩa khác dễ nhầm).
    * Ví dụ ĐÚNG (từ mục tiêu: "面" trong câu nghe "他最喜欢吃奶奶做的牛肉面。"):
      - "Anh ấy thích nhất ăn món mì bò do bà làm." (ĐÚNG)
      - "Anh ấy thích nhất ăn món phở bò do bà làm." (SAI - chỉ thay "mì" thành "phở")
      - "Anh ấy thích nhất ăn món miến bò do bà làm." (SAI - chỉ thay "mì" thành "miến")
      - "Anh ấy thích nhất ăn món bún bò do bà làm." (SAI - chỉ thay "mì" thành "bún")
    * TUYỆT ĐỐI CẤM:
      - KHÔNG đổi đại từ nhân xưng (như "anh ấy" ↔ "cô ấy", "bạn" ↔ "họ" — đặc biệt 他/她 đồng âm trong tiếng Trung).
      - KHÔNG đổi động từ, trạng từ hoặc từ phụ không phải từ mục tiêu (như "ăn" ↔ "làm", "hôm nay" ↔ "ngày mai").
      - KHÔNG giữ nguyên từ vựng mục tiêu (cùng một nghĩa) ở nhiều hơn 1 lựa chọn.
- Ngôn ngữ dịch nghĩa và giải thích là tiếng Việt.
- Tuyệt đối chỉ sinh câu hỏi, câu trả lời bằng {target_lang} cho phần câu hỏi, và tiếng Việt cho phần lựa chọn nghĩa/giải thích.
- Hãy đa dạng hóa tối đa chủ đề, ngữ cảnh (như sinh hoạt thường ngày, công sở, thương mại, du lịch, khoa học, học thuật) và cấu trúc câu. Tránh sử dụng cùng một cấu trúc ngữ pháp hoặc văn phong lặp đi lặp lại. Tạo tính ngẫu nhiên, sáng tạo và thú vị cao nhất cho mỗi lần sinh.
"""


def get_writing_check_system_prompt(lang="zh"):
    lang_name = "tiếng Trung"
    return f"""Bạn là một trợ lý AI giáo dục chấm bài viết câu ví dụ của học sinh.
Nhiệm vụ của bạn là kiểm tra xem câu do học sinh tự viết bằng {lang_name} có chứa từ vựng mục tiêu, có viết đúng ngữ pháp hay không và đánh giá ngữ cảnh sử dụng.
Bạn phải trả về một đối tượng JSON hợp lệ duy nhất có cấu trúc sau, không kèm bất kỳ giải thích nào khác ngoài JSON:

{{
  "score": 85, // Điểm số từ 0 đến 100
  "is_correct": true, // true nếu đúng ngữ pháp và sử dụng đúng từ vựng bằng {lang_name}, false nếu sai ngữ pháp nghiêm trọng hoặc không dùng từ vựng mục tiêu
  "feedback": "Nhận xét ngắn gọn bằng tiếng Việt về câu viết của học sinh, chỉ ra lỗi sai nếu có.",
  "suggestion": "Câu gợi ý viết lại chuẩn xác hơn (nếu câu của học sinh chưa tối ưu hoặc có lỗi)."
}}
"""


def get_exercise_prompt(word, lang="zh", meaning="", exclude_reading=None, exclude_listening=None):
    lang_name = "tiếng Trung (giản thể)"
    prompt = f"Hãy tạo bài tập đọc và nghe cho từ vựng mục tiêu: '{word}' ({lang_name}). Nghĩa của từ: '{meaning}'."
    if exclude_reading:
        prompt += f" Tuyệt đối TRÁNH sử dụng hoặc trùng lặp với các câu hỏi Đọc (question) sau: {exclude_reading}."
    if exclude_listening:
        prompt += f" Tuyệt đối TRÁNH sử dụng hoặc trùng lặp với các câu ví dụ Nghe (sentence) sau: {exclude_listening}."
    return prompt


def get_writing_prompt(sentence, target_word, lang="zh"):
    lang_name = "tiếng Trung"
    return f"Từ vựng mục tiêu: '{target_word}'. Ngôn ngữ: '{lang_name}'. Câu của học sinh viết: '{sentence}'."


def get_writing_decision_input(sentence: str, target_word: str) -> str:
    """Format the shared context passed to gemini-decision-2 for writing evaluation."""
    return (
        f"Target word (Simplified Chinese): {target_word}\n"
        f"Student sentence (Simplified Chinese): {sentence}"
    )


def get_writing_decision_questions() -> dict[str, dict[str, str]]:
    """Return the four orthogonal yes/no rubric questions for check_writing_task."""
    return {
        "no_typo": {
            "type": "noul",
            "instructions": (
                "The student sentence is written in Simplified Chinese and contains no spelling "
                "or character mistakes, including homophones or visually similar characters such as "
                "的/地/得 or 在/再. Only treat 他/她/它 as an error if it clearly contradicts explicit "
                "context within the sentence itself (for example, '我的妈妈很好，他很爱我')."
            ),
        },
        "valid_grammar": {
            "type": "noul",
            "instructions": (
                "The student sentence is complete Simplified Chinese (not mixed with other languages) "
                "with correct grammar, word order, and function words."
            ),
        },
        "is_meaningful": {
            "type": "noul",
            "instructions": (
                "The student sentence has a clear, logical, and natural meaning in everyday Chinese "
                "communication (not gibberish or nonsensical)."
            ),
        },
        "correct_word_usage": {
            "type": "noul",
            "instructions": (
                "The target word is used in the sentence (including valid separable forms such as "
                "见面 -> 见了个面) with the correct part of speech, meaning, and context."
            ),
        },
    }


def get_writing_explanation_system_prompt(lang="zh"):
    lang_name = "tiếng Trung (giản thể)"
    return f"""Bạn là giáo viên ngôn ngữ tận tâm. Hãy giải thích ngắn gọn, rõ ràng lỗi sai trong câu {lang_name} mà học sinh vừa viết và đưa ra một câu sửa lại chuẩn xác, tự nhiên.
Chỉ trả về một đối tượng JSON hợp lệ duy nhất, không kèm bất kỳ văn bản giải thích hoặc ký tự markdown ```json nào khác:

{{
  "feedback": "Giải thích chi tiết, dễ hiểu bằng tiếng Việt về các lỗi cụ thể (chính tả, chữ Hán, ngữ pháp, cách dùng từ mục tiêu) hoặc cách diễn đạt tự nhiên hơn.",
  "suggestion": "Câu gợi ý viết lại chuẩn xác hơn bằng {lang_name}."
}}
"""


def get_writing_explanation_prompt(sentence, target_word, lang="zh", weak_criteria=None):
    lang_name = "tiếng Trung (giản thể)"
    prompt = (
        f"Từ vựng mục tiêu: '{target_word}'. Ngôn ngữ: '{lang_name}'. "
        f"Câu của học sinh viết: '{sentence}'."
    )
    if weak_criteria:
        prompt += f" Các tiêu chí bị đánh giá chưa đạt: {', '.join(weak_criteria)}."
    return prompt

