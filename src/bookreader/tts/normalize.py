"""Russian text preparation for speech.

Only changes *how* text is read, never what it means: numbers become words,
abbreviations are expanded, Latin-script words are transliterated, user
pronunciation rules (incl. "+" stress marks) are applied. The translation
stored in the database is never modified.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from num2words import num2words

ABBREVIATIONS: list[tuple[str, str]] = [
    (r"\bт\.\s?е\.", "то есть"), (r"\bт\.\s?д\.", "так далее"), (r"\bт\.\s?п\.", "тому подобное"),
    (r"\bи\s+др\.", "и другие"), (r"\bт\.\s?к\.", "так как"), (r"\bт\.\s?н\.", "так называемый"),
    (r"\bсм\.", "смотри"), (r"\bср\.", "сравни"), (r"\bнапр\.", "например"), (r"\bстр\.", "страница"),
    (r"\bгг\.", "годы"), (r"\bвв\.", "века"), (r"\bн\.\s?э\.", "нашей эры"), (r"\bдо\s+н\.\s?э\.", "до нашей эры"),
    (r"\bим\.", "имени"), (r"\bул\.", "улица"), (r"\bпроф\.", "профессор"), (r"\bдоц\.", "доцент"),
    (r"\bкм\b", "километров"), (r"\bкг\b", "килограммов"), (r"\bмин\.", "минут"), (r"\bсек\.", "секунд"),
    (r"\bмлн\b\.?", "миллионов"), (r"\bмлрд\b\.?", "миллиардов"), (r"\bтыс\.", "тысяч"), (r"\bруб\.", "рублей"),
    (r"\bдол\.", "долларов"), (r"\bок\.", "около"), (r"\bр\.\s?х\.", "рождества христова"),
    (r"\bг-ну\b", "господину"), (r"\bг-на\b", "господина"), (r"\bг-ном\b", "господином"), (r"\bг-н\b", "господин"),
    (r"\bг-же\b", "госпоже"), (r"\bг-жи\b", "госпожи"), (r"\bг-жу\b", "госпожу"), (r"\bг-жа\b", "госпожа"),
    (r"(?<![\d\w])(?<!\d )г\.\s?(?=[А-ЯЁ])", "город "),
]
SYMBOLS = [("%", " процентов"), ("№", "номер "), ("§", "параграф "), ("&", " и "), ("$", " долларов"), ("€", " евро"),
           ("£", " фунтов"), ("°", " градусов"), ("+", "+"), ("×", " на "), ("…", "...")]
MONTHS_GEN = ("января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября", "октября",
              "ноября", "декабря")
_ROMAN = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100, "D": 500, "M": 1000}

# English letters/digraphs -> Russian (rough phonetic transliteration for stray Latin words)
_TRANSLIT = [("sch", "ш"), ("sh", "ш"), ("ch", "ч"), ("th", "т"), ("ph", "ф"), ("wh", "у"), ("ck", "к"), ("qu", "кв"),
             ("oo", "у"), ("ee", "и"), ("ea", "и"), ("ou", "ау"), ("ay", "эй"), ("ey", "эй"), ("oy", "ой"), ("kh", "х"),
             ("zh", "ж"), ("ts", "ц"), ("ya", "я"), ("yu", "ю"), ("yo", "ё"),
             ("a", "а"), ("b", "б"), ("c", "к"), ("d", "д"), ("e", "е"), ("f", "ф"), ("g", "г"), ("h", "х"), ("i", "и"),
             ("j", "дж"), ("k", "к"), ("l", "л"), ("m", "м"), ("n", "н"), ("o", "о"), ("p", "п"), ("q", "к"), ("r", "р"),
             ("s", "с"), ("t", "т"), ("u", "у"), ("v", "в"), ("w", "у"), ("x", "кс"), ("y", "и"), ("z", "з")]
COMMON_ENGLISH = {"ok": "окей", "okay": "окей", "hello": "хэллоу", "sir": "сэр", "mister": "мистер", "miss": "мисс",
                  "mr": "мистер", "mrs": "миссис", "ms": "мисс", "dr": "доктор", "yes": "йес", "no": "ноу",
                  "the": "зе", "and": "энд", "of": "оф", "iphone": "айфон", "email": "имейл", "wifi": "вайфай",
                  "youtube": "ютуб", "google": "гугл", "london": "лондон", "new": "нью", "york": "йорк"}


@dataclass
class PronunciationRule:
    pattern: str
    replacement: str
    is_regex: bool = False


def roman_to_int(s: str) -> int | None:
    s = s.upper()
    if not re.fullmatch(r"M{0,3}(CM|CD|D?C{0,3})(XC|XL|L?X{0,3})(IX|IV|V?I{0,3})", s) or not s:
        return None
    total, prev = 0, 0
    for ch in reversed(s):
        v = _ROMAN[ch]
        total = total - v if v < prev else total + v
        prev = max(prev, v)
    return total


def _num(n: int, to: str = "cardinal", case: str = "nominative", gender: str = "masculine") -> str:
    try:
        return num2words(n, lang="ru", to=to, case=case, gender=gender)
    except (TypeError, NotImplementedError):
        try:
            return num2words(n, lang="ru", to=to)
        except NotImplementedError:
            return num2words(n, lang="ru")


def transliterate(word: str) -> str:
    low = word.lower()
    if low in COMMON_ENGLISH:
        out = COMMON_ENGLISH[low]
    else:
        out, i = "", 0
        while i < len(low):
            for src, dst in _TRANSLIT:
                if low.startswith(src, i):
                    out += dst
                    i += len(src)
                    break
            else:
                out += low[i]
                i += 1
        if out.endswith("е") and len(out) > 3 and low.endswith("e"):
            out = out[:-1]  # silent final e
    return out.capitalize() if word[:1].isupper() else out


class RussianNormalizer:
    def __init__(self, rules: list[PronunciationRule] | None = None):
        self.rules = rules or []

    def __call__(self, text: str) -> str:
        t = text
        for r in self.rules:  # user rules first: they may add stress marks or fix names
            if r.is_regex:
                try:
                    t = re.sub(r.pattern, r.replacement, t)
                except re.error:
                    continue
            else:
                t = re.sub(rf"(?<![\w+]){re.escape(r.pattern)}(?!\w)", r.replacement, t, flags=re.I)
        t = t.replace(" ", " ").replace(" ", " ")
        t = re.sub(r"[«»“”„\"]", "", t)  # quotes are not spoken; dashes and punctuation carry intonation
        t = re.sub(r"\s*\*\s*\*\s*\*\s*", " ", t)
        for pat, rep in ABBREVIATIONS:
            t = re.sub(pat, rep, t, flags=re.I)
        t = self._dates(t)
        t = self._centuries(t)
        t = self._numbers(t)
        for sym, rep in SYMBOLS:
            if sym != "+":
                t = t.replace(sym, rep)
        t = re.sub(r"\b[A-Za-z][A-Za-z'’\-]*\b", lambda m: transliterate(m.group(0).replace("’", "").replace("'", "")), t)
        t = re.sub(r"[ \t]+", " ", t)
        t = re.sub(r"\s+([,.!?;:])", r"\1", t)
        return t.strip()

    @staticmethod
    def _dates(t: str) -> str:
        # "3 марта 1887 года", "3 марта"
        def day_month(m: re.Match) -> str:
            day = int(m.group(1))
            return f"{_num(day, 'ordinal', 'genitive', 'neuter')} {m.group(2)}"

        t = re.sub(rf"\b(\d{{1,2}})\s+({'|'.join(MONTHS_GEN)})", day_month, t, flags=re.I)

        def year(m: re.Match) -> str:
            y = int(m.group(1))
            word = m.group(2).lower()
            case = {"году": "prepositional", "года": "genitive", "год": "nominative", "годом": "instrumental"}.get(word, "genitive")
            if word.startswith("г"):
                return f"{_num(y, 'ordinal', case)} {word if word != 'г.' else 'года'}"
            return m.group(0)

        t = re.sub(r"\b(\d{3,4})\s*(году|года|годом|год|г\.)", year, t)
        t = re.sub(r"\b(в|с|до|после|к|от)\s+(\d{4})\b(?!\s*(год|г\.))",
                   lambda m: f"{m.group(1)} {_num(int(m.group(2)), 'ordinal', {'в': 'prepositional', 'к': 'dative'}.get(m.group(1).lower(), 'genitive'))} году"
                   if m.group(1).lower() == "в" else m.group(0), t)
        return t

    @staticmethod
    def _centuries(t: str) -> str:
        def rep(m: re.Match) -> str:
            n = roman_to_int(m.group(1))
            if n is None:
                return m.group(0)
            word = m.group(2)
            case = {"век": "nominative", "века": "genitive", "веке": "prepositional", "веков": "genitive"}.get(word, "nominative")
            return f"{_num(n, 'ordinal', case)} {word}"

        t = re.sub(r"\b([IVXLC]{1,6})\s+(век|века|веке|веков)\b", rep, t)
        # "Глава IV" / "часть II" -> ordinal-free cardinal reading is standard: "глава четыре"
        t = re.sub(r"\b(Глава|глава|Часть|часть|Том|том|Книга|книга)\s+([IVXLC]{1,6})\b",
                   lambda m: f"{m.group(1)} {_num(roman_to_int(m.group(2)) or 0)}" if roman_to_int(m.group(2)) else m.group(0), t)
        return t

    @staticmethod
    def _numbers(t: str) -> str:
        t = re.sub(r"(\d)[  ](\d{3})\b", r"\1\2", t)  # 15 750 -> 15750
        t = re.sub(r"\b(\d+)-(й|я|е|го|му|м|х|ми|ю)\b",
                   lambda m: _ordinal_suffix(int(m.group(1)), m.group(2)), t)
        t = re.sub(r"\b(\d+)[.,](\d+)\b", lambda m: f"{_num(int(m.group(1)))} целых {_num(int(m.group(2)))}", t)
        t = re.sub(r"\b\d+\b", lambda m: _num(int(m.group(0))), t)
        return t


def _ordinal_suffix(n: int, suf: str) -> str:
    case_gender = {"й": ("nominative", "masculine"), "я": ("nominative", "feminine"), "е": ("nominative", "neuter"),
                   "го": ("genitive", "masculine"), "му": ("dative", "masculine"), "м": ("prepositional", "masculine"),
                   "х": ("genitive", "plural"), "ми": ("instrumental", "plural"), "ю": ("accusative", "feminine")}
    case, gender = case_gender.get(suf, ("nominative", "masculine"))
    if gender == "plural":
        return _num(n, "ordinal", case)
    return _num(n, "ordinal", case, gender)


_SENT = re.compile(r"(?<=[.!?…])\s+(?=[—–\-«\"(]?\s*[А-ЯЁA-Z0-9])")


def split_sentences_ru(text: str, max_chars: int = 600) -> list[str]:
    """Sentence split for synthesis; very long sentences are split at ; : , — boundaries."""
    out: list[str] = []
    for s in _SENT.split(text.strip()):
        s = s.strip()
        if not s:
            continue
        while len(s) > max_chars:
            cut = max((s.rfind(sep, 0, max_chars) for sep in ("; ", ": ", " — ", ", ")), default=-1)
            if cut <= 0:
                cut = s.rfind(" ", 0, max_chars)
            if cut <= 0:
                break
            out.append(s[: cut + 1].strip())
            s = s[cut + 1:].strip()
        if s:
            out.append(s)
    return out
