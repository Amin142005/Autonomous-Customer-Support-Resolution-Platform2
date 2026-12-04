"""Shared tokeniser for fake embeddings and keyword search, so both see words the same way.

English and Arabic go through one pass. Unicode letters and digits are kept; Arabic diacritics and
tatweel are removed; the common Arabic letter variants are folded (أ إ آ -> ا, ة -> ه, ى -> ي); a
leading definite article (ال) is dropped; English plural and past suffixes are stripped. The folding
is what makes "الفاتورة" and "فاتورة" the same term, so an Arabic ticket can match an Arabic
article without a real embedding model.
"""

import re

_WORD = re.compile(r"\w+", re.UNICODE)

_ENGLISH_STOPWORDS = frozenset(
    [
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "but",
        "by",
        "can",
        "do",
        "for",
        "from",
        "had",
        "has",
        "have",
        "how",
        "i",
        "if",
        "in",
        "into",
        "is",
        "it",
        "its",
        "my",
        "no",
        "not",
        "of",
        "on",
        "or",
        "our",
        "so",
        "that",
        "the",
        "their",
        "them",
        "then",
        "there",
        "these",
        "they",
        "this",
        "to",
        "up",
        "was",
        "we",
        "were",
        "what",
        "when",
        "which",
        "who",
        "will",
        "with",
        "you",
        "your",
    ]
)

# Function words only. A content word in here would silently remove the signal a query needs.
_ARABIC_STOPWORDS = frozenset(
    [
        "من",
        "في",
        "على",
        "عن",
        "إلى",
        "انا",
        "أنا",
        "هو",
        "هي",
        "هذا",
        "هذه",
        "ذلك",
        "التي",
        "الذي",
        "مع",
        "كان",
        "كانت",
        "لا",
        "ما",
        "يا",
        "لو",
        "قد",
        "كل",
        "بعد",
        "قبل",
        "بين",
        "حتى",
        "ان",
        "أن",
        "إن",
        "اي",
        "أي",
        "هل",
        "لم",
        "لن",
        "لكن",
        "كما",
        "أو",
        "او",
        "ثم",
        "به",
        "له",
        "فيه",
        "فيها",
        "مش",
        "ده",
        "دي",
        "دول",
        "كده",
        "بقى",
        "كمان",
        "يعني",
        "جدا",
        "اوي",
        "أوي",
        "اللي",
        "احنا",
        "هما",
        "انت",
        "انتي",
        "حضرتك",
        "بس",
    ]
)

_ARABIC_MARKS = re.compile("[\u0610-\u061a\u064b-\u065f\u0670\u06d6-\u06ed\u0640]")
_ARABIC_FOLD = str.maketrans(
    {
        "أ": "ا",  # alef with hamza above
        "إ": "ا",  # alef with hamza below
        "آ": "ا",  # alef with madda
        "ٱ": "ا",  # alef wasla
        "ة": "ه",  # taa marbuta
        "ى": "ي",  # alef maqsura
        "ؤ": "و",  # waw with hamza
        "ئ": "ي",  # yaa with hamza
    }
)
_ARABIC_RANGE = re.compile("[\u0600-\u06ff]")
_CONJUNCTION = "و"
_DEFINITE_ARTICLE = "ال"


def normalize(word: str) -> str:
    """Fold an Arabic word to one spelling; leave anything else alone.

    Strips a leading conjunction (والراوتر -> الراوتر) and then the definite article
    (الفاتورة -> فاتورة), so the same word written with or without them is one term. Both cuts need
    a word long enough that the remainder is still a word, which is why the length guards exist.
    """
    folded = _ARABIC_MARKS.sub("", word).translate(_ARABIC_FOLD)
    if len(folded) > 5 and folded.startswith(_CONJUNCTION):
        folded = folded[len(_CONJUNCTION) :]
    if len(folded) > 4 and folded.startswith(_DEFINITE_ARTICLE):
        folded = folded[len(_DEFINITE_ARTICLE) :]
    return folded


def stem(word: str) -> str:
    """A deliberately crude suffix stripper: ``codes`` and ``code`` meet, ``locked`` and ``lock``."""
    for suffix in ("ing", "ed", "es", "s"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            return word[: -len(suffix)]
    return word


STOPWORDS = _ENGLISH_STOPWORDS | {normalize(w) for w in _ARABIC_STOPWORDS}


def has_arabic(text: str) -> bool:
    """True when the text contains Arabic letters (used to pick the language of a heading)."""
    return bool(_ARABIC_RANGE.search(text or ""))


def _is_stopword(word: str) -> bool:
    """True for a stopword, including one carrying a short prefix (ومش, وفيه, بالله)."""
    if word in STOPWORDS:
        return True
    return len(word) > 2 and word[0] in "وبلك" and word[1:] in STOPWORDS


def tokenize(text: str) -> list[str]:
    tokens = []
    for raw in _WORD.findall(text.lower()):
        word = normalize(raw)
        if not word or _is_stopword(word):
            continue
        tokens.append(stem(word))
    return tokens
