"""English-only filter. No dependencies: common English function words make up roughly a
third of running English text and almost none of German, Icelandic, Spanish, etc."""
import re

STOPWORDS = frozenset("""
the of and to a in is it that for on was with as be at by this are from or have an not but
his her they you he she we i their which has had were been will would can its all there one
what about more when who so if no out up into than them only some other also just do how our
my your these those after over new like most may should could where then because between
""".split())

# Function words of other languages a search can surface (German, Nordic, Dutch, Romance).
FOREIGN = frozenset("""
der die das und von im mit für ist ein eine den des dem zu auf nicht auch sich wie über
og að er í á við fyrir sem um frá ekki það eru var hann hún með af til en og är på för det som
och inte het een van zijn niet ook voor el los las y del que por para con una es le les et du
une est pour dans sur pas qui il della di che per non sono
""".split())

WORD = re.compile(r"[^\W\d_]+", re.UNICODE)
NON_ENGLISH_LETTERS = re.compile(r"[þðæøåäöüßñçãõœ]", re.IGNORECASE)


def is_english(text: str, min_words: int = 6) -> "bool | None":
    """True/False, or None when the text is too short to tell (keep it then)."""
    text = re.sub(r"<[^>]+>", " ", text or "")
    words = [w.lower() for w in WORD.findall(text)]
    if len(words) < min_words:
        # Too short for word counts; letters like þ ð ß give a short title away.
        return False if len(NON_ENGLISH_LETTERS.findall(text)) >= 2 else None
    en = sum(w in STOPWORDS for w in words)
    foreign = sum(w in FOREIGN for w in words)
    if len(words) < 25:  # a title + snippet: headlines drop function words
        if foreign > en:
            return False
        return en / len(words) >= 0.08 or not NON_ENGLISH_LETTERS.search(text)
    return en / len(words) >= 0.12 and foreign < en


def not_english(text: str, min_words: int = 6) -> bool:
    return is_english(text, min_words) is False
