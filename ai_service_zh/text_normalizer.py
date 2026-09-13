"""
Chinese text normalization for pronunciation scoring.
Handles punctuation removal and basic text cleanup for alignment.
"""
import re
import unicodedata


def normalize_chinese_text(text: str) -> str:
    """
    Normalize Chinese text for pronunciation alignment:
    strip punctuation, normalize Unicode to NFC, remove digits, and collapse spaces.
    """
    if not text or not text.strip():
        return ""

    text = unicodedata.normalize('NFC', text)

    chinese_punct = r'[，。！？、；：""''（）《》【】…—·「」『』〈〉〔〕\u3000]'
    text = re.sub(chinese_punct, ' ', text)

    ascii_punct = r'[!"#$%&\'()*+,\-./:;<=>?@\[\\\]^_`{|}~]'
    text = re.sub(ascii_punct, ' ', text)

    text = re.sub(r'\d+', '', text)

    text = re.sub(r'\s+', ' ', text).strip()

    return text


def clean_text_for_scoring(text: str, lang: str = 'zh') -> str:
    """Strip non-scorable characters for pronunciation scoring."""
    if not text or not text.strip():
        return ""

    if lang == 'zh':
        return re.sub(r'[^\u4e00-\u9fa5]', '', text)
    else:
        return re.sub(r"[^a-zA-Z']", '', text)


def get_pinyin_for_text(text: str) -> list:
    """
    Get pinyin for Chinese text. Returns list of (char, pinyin) tuples.
    Requires pypinyin to be installed.
    """
    try:
        from pypinyin import pinyin, Style
        chars = normalize_chinese_text(text).replace(' ', '')
        py_list = pinyin(chars, style=Style.TONE3, errors='ignore')
        result = []
        for char, py in zip(chars, py_list):
            result.append({
                'character': char,
                'pinyin': py[0] if py else '',
            })
        return result
    except ImportError:
        # Fallback if pypinyin not available
        return [{'character': c, 'pinyin': ''} for c in text if c.strip()]
