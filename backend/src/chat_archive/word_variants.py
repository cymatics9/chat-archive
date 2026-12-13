"""Chat slang lexicon, emoji-hybrid tokenizer, automatic new-word discovery,
homophone/meme variant grouping, custom overrides, and optional AI word-list clustering.
"""

from __future__ import annotations

import collections
import functools
import json
import math
import re
import sqlite3
import urllib.error
import urllib.request
from typing import Any, Iterable

import jieba
from pypinyin import lazy_pinyin

VARIANT_RULES_SETTING_KEY = "word_variant_rules"
_LEXICON_LOADED = False

# Curated built-in modern Chinese chat / internet slang / dialect / meme variant groups.
# Each tuple is (canonical_display_word, [variant_1, variant_2, ...]).
BUILTIN_VARIANT_GROUPS: list[tuple[str, list[str]]] = [
    ("寄吧", ["寄吧", "几把", "鸡巴", "鸡吧", "集吧", "坤吧", "困吧", "jb", "jiba", "🐔8️⃣", "🐔8", "🐔吧", "🐔巴", "🏀吧", "🏀8️⃣"]),
    ("卧槽", ["卧槽", "我操", "我草", "我艹", "沃槽", "沃日", "我日", "我擦", "wc", "woc", "wtm"]),
    ("牛逼", ["牛逼", "牛批", "牛比", "牛啤", "牛蛙", "nb", "🐮🍺", "🐮逼", "🐮批", "🐮比"]),
    ("傻逼", ["傻逼", "煞笔", "傻比", "沙比", "傻b", "沙雕", "sb", "2b", "傻缺"]),
    ("妈的", ["妈的", "他妈", "他妈的", "tm", "tmd", "🐴的", "🐎的", "尼玛", "nmsl"]),
    ("笑死", ["笑死", "笑死我了", "xswl", "hhh", "hhhh", "hhhhh", "233", "2333", "23333", "😂", "🤣"]),
    ("草", ["艹", "焯", "🌿", "草泥马", "cnm"]),
    ("绷不住", ["绷不住", "崩不住", "难绷", "绷了"]),
    ("离谱", ["离谱", "离大谱", "太离谱", "真离谱"]),
    ("逆天", ["逆天", "逆大天", "太逆天", "真逆天"]),
    ("确实", ["确实", "雀食", "确食", "qs"]),
    ("寄了", ["寄了", "凉了", "寄掉", "暴毙", "💀", "⚰️"]),
    ("小丑", ["小丑", "🤡"]),
    ("吃瓜", ["吃瓜", "🍉"]),
    ("摸鱼", ["摸鱼", "🐟"]),
    ("酸了", ["酸了", "🍋"]),
    ("摆烂", ["摆烂", "开摆", "躺平"]),
    ("无语", ["无语", "汗流浃背", "流汗", "😅"]),
    ("呜呜", ["呜呜", "呜呜呜", "555", "5555", "😭"]),
    ("人机", ["人机", "入机"]),
    ("抽象", ["抽象", "抽像", "太抽象", "纯抽象"]),
    ("破防", ["破防", "破大防", "急了"]),
    ("爆典", ["爆典", "典中典", "太典"]),
    ("啥子", ["啥子", "啥玩意", "什么鬼", "啥东西"]),
    ("有一说一", ["有一说一", "u1s1"]),
    ("不懂就问", ["不懂就问", "bdjw"]),
    ("你说得对", ["你说得对", "nsdd"]),
    ("永远的神", ["永远的神", "yyds"]),
    ("666", ["666", "6666", "6️⃣6️⃣", "👍"]),
    ("答辩", ["答辩", "大便", "拉胯", "💩"]),
    ("牛魔", ["牛魔", "牛马", "🐮🐴"]),
    ("牢大", ["牢大", "曼巴", "🚁"]),
    ("哈基米", ["哈基米", "哈吉米"]),
    ("反串", ["反串", "串子"]),
    ("可以", ["ok", "kk", "okay", "妥妥", "没毛病"]),
    ("兄弟", ["兄弟", "兄弟们", "哥们", "不是哥们", "老哥"]),
]

# Additional modern chat vocabulary to prevent jieba from shattering into single characters.
EXTRA_CHAT_LEXICON: list[str] = [
    "好家伙", "家人们", "大佬", "萌新", "欧皇", "非酋", "氪金", "白嫖",
    "开黑", "上分", "掉分", "排位", "坐牢", "社死", "内卷", "真香",
    "打工人", "干饭", "唐氏", "乐子", "差不多得了", "绝绝子", "真不错",
    "emo", "yyds", "xswl", "u1s1", "bdjw", "nsdd", "nmsl", "tmd", "woc",
    "hhh", "hhhh", "233", "2333", "555", "666", "jiba", "jb", "nb", "sb", "wc", "qs", "kk",
]

# Emoji-to-Chinese-reading map for automatic slang homophone/meme normalization.
EMOJI_READINGS: dict[str, str] = {
    "🐔": "ji",
    "🐓": "ji",
    "🐣": "ji",
    "🐥": "ji",
    "🏀": "ji",
    "8️⃣": "ba",
    "8": "ba",
    "6️⃣": "liu",
    "🐮": "niu",
    "🐄": "niu",
    "🍺": "bi",
    "🍻": "bi",
    "🐴": "ma",
    "🐎": "ma",
    "🐶": "gou",
    "🐕": "gou",
    "🐢": "gui",
    "🐟": "yu",
    "🍉": "gua",
    "🍋": "suan",
    "💩": "shi",
    "🌿": "cao",
    "🤡": "chou",
    "💀": "ji",
    "🔥": "huo",
    "💧": "shui",
    "🧠": "nao",
    "💊": "yao",
    "🐸": "wa",
    "🐒": "hou",
    "🐘": "xiang",
    "🦌": "lu",
}

# Single-character emojis / symbols allowed as standalone tokens even though len == 1.
_EMOJI_UNIT = (
    r"(?:"
    r"[0-9#*]\ufe0f?\u20e3"
    r"|[\U0001F1E6-\U0001F1FF]{2}"
    r"|[\U0001F300-\U0001FAFF\u2600-\u27BF](?:[\ufe0e\ufe0f]?[\U0001F3FB-\U0001F3FF]?)"
    r"(?:\u200d[\U0001F300-\U0001FAFF\u2600-\u27BF][\ufe0e\ufe0f]?[\U0001F3FB-\U0001F3FF]?)*"
    r")"
)
_EMOJI_UNIT_RE = re.compile(_EMOJI_UNIT)
_EMOJI_SUFFIX_MAP: dict[str, tuple[str, ...]] = {
    "🐔": ("吧", "巴", "8"),
    "🐓": ("吧", "巴", "8"),
    "🏀": ("吧", "巴", "8"),
    "🐮": ("逼", "批", "比", "啤", "马", "魔", "蛙"),
    "🐄": ("逼", "批", "比", "啤"),
    "🐴": ("的",),
    "🐎": ("的",),
    "🐶": ("东西",),
}
_EMOJI_EXACT_PAIRS: set[tuple[str, str]] = {
    ("🐔", "8️⃣"), ("🐓", "8️⃣"), ("🏀", "8️⃣"),
    ("🐮", "🍺"), ("🐮", "🍻"), ("🐮", "🐴"), ("🐮", "🐎"),
    ("6️⃣", "6️⃣"), ("💀", "⚰️"),
}
_CJK_CHAR_RE = re.compile(r"^[\u4e00-\u9fff]$")
_ASCII_WORD_RE = re.compile(r"^[a-z0-9_]+$")

# Common single-char Chinese function words that shouldn't anchor discovered new words.
_FUNC_CHARS = set(
    "的了是在我有你他她它都不没这就那啊吗呢呀哦嗯么着过给把被让和跟与及从对向到去来很太更最也还又再才要会能想说看买吃喝玩用做打拿走跑坐站上下左右前后里外大小多少好坏"
)

# Short chat abbreviations that are genuinely meaningful despite being 2 ASCII chars.
_SHORT_SLANG_ASCII = {"jb", "nb", "sb", "wc", "tm", "qs", "kk", "ok", "2b", "gg", "ez", "xd", "qaq", "orz"}

# Snapshot of original jieba word frequencies BEFORE we inject custom slang words,
# so generic pinyin auto-grouping can distinguish standard dictionary words from slang.
_STD_JIEBA_FREQ: dict[str, int] | None = None


def normalize_token_key(token: str) -> str:
    """Normalize casing and emoji variation selectors for consistent matching."""
    t = token.strip().lower()
    if not t:
        return ""
    # Normalize keycap sequences so '8\u20e3' and '8\ufe0f\u20e3' share one key ('8️⃣').
    t = re.sub(r"([0-9#*])\ufe0f?\u20e3", lambda m: m.group(1) + "\ufe0f\u20e3", t)
    # Strip trailing variation selector on non-keycap emojis so ⚰ and ⚰️ share one key.
    t = re.sub(r"([\U0001F300-\U0001FAFF\u2600-\u27BF])\ufe0f(?!\u20e3)", r"\1", t)
    return t


def _has_emoji(text: str) -> bool:
    return bool(_EMOJI_UNIT_RE.search(text))


def ensure_chat_lexicon_loaded() -> None:
    """Inject modern chat slang lexicon into jieba once (idempotent)."""
    global _LEXICON_LOADED, _STD_JIEBA_FREQ
    if _LEXICON_LOADED:
        return
    jieba.initialize()
    if _STD_JIEBA_FREQ is None:
        _STD_JIEBA_FREQ = dict(jieba.dt.FREQ)
    seen: set[str] = set()
    for canonical, variants in BUILTIN_VARIANT_GROUPS:
        for w in (canonical, *variants):
            if not _has_emoji(w) and len(w) >= 2 and w not in seen:
                seen.add(w)
                jieba.add_word(w, freq=5000)
    for w in EXTRA_CHAT_LEXICON:
        if len(w) >= 2 and w not in seen:
            seen.add(w)
            jieba.add_word(w, freq=5000)
    _LEXICON_LOADED = True


def _is_standard_dict_word(word: str) -> bool:
    """Return True if word is a well-established standard Chinese dictionary entry."""
    if _STD_JIEBA_FREQ is None:
        return False
    return int(_STD_JIEBA_FREQ.get(word, 0)) >= 200


def _iter_base_segments(text: str):
    """Yield (kind, raw_text, start, end) splitting emoji/hybrid spans from plain text."""
    n = len(text)
    if not _EMOJI_UNIT_RE.search(text):
        if n:
            yield "text", text, 0, n
        return
    pos = 0
    for m in _EMOJI_UNIT_RE.finditer(text):
        if m.start() < pos:
            continue
        if m.start() > pos:
            yield "text", text[pos:m.start()], pos, m.start()
        e1_raw = m.group(0)
        e1_key = normalize_token_key(e1_raw)
        end = m.end()

        # Check adjacent second emoji forming a known or phonetic compound (e.g. 🐔8️⃣, 🐮🍺).
        m2 = _EMOJI_UNIT_RE.match(text, end)
        if m2:
            e2_key = normalize_token_key(m2.group(0))
            if (e1_key, e2_key) in _EMOJI_EXACT_PAIRS or (
                e1_key != e2_key and e1_key in EMOJI_READINGS and e2_key in EMOJI_READINGS
            ):
                end = m2.end()
        elif e1_key in _EMOJI_SUFFIX_MAP and end < n:
            for suf in _EMOJI_SUFFIX_MAP[e1_key]:
                if text.startswith(suf, end):
                    end += len(suf)
                    break

        yield "emoji", text[m.start():end], m.start(), end
        pos = end
    if pos < n:
        yield "text", text[pos:], pos, n


def discover_corpus_new_words(
    texts: Iterable[str],
    stopwords: set[str],
    *,
    min_freq: int = 3,
    min_docs: int = 2,
    max_words: int = 80,
    max_sample_docs: int = 15000,
) -> frozenset[str]:
    """Discover recurring 2-3 char Chinese chat slang/catchphrases shattered by jieba."""
    ensure_chat_lexicon_loaded()
    text_list = texts if isinstance(texts, (list, tuple)) else list(texts)
    if len(text_list) > max_sample_docs:
        step = max(1, len(text_list) // max_sample_docs)
        text_list = text_list[::step][:max_sample_docs]

    char_counts: collections.Counter[str] = collections.Counter()
    cand_counts: collections.Counter[str] = collections.Counter()
    cand_docs: dict[str, set[int]] = collections.defaultdict(set)
    left_ctx: dict[str, set[str]] = collections.defaultdict(set)
    right_ctx: dict[str, set[str]] = collections.defaultdict(set)
    total_chars = 0

    for doc_idx, body in enumerate(text_list):
        if not body:
            continue
        for kind, seg, _, _ in _iter_base_segments(body):
            if kind != "text":
                continue
            toks = list(jieba.cut(seg))
            for t in toks:
                if _CJK_CHAR_RE.match(t):
                    char_counts[t] += 1
                    total_chars += 1
            # Inspect runs of consecutive single-char CJK tokens (shattered by jieba).
            i = 0
            n = len(toks)
            while i < n:
                if not _CJK_CHAR_RE.match(toks[i]):
                    i += 1
                    continue
                j = i
                while j < n and _CJK_CHAR_RE.match(toks[j]):
                    j += 1
                run_len = j - i
                if run_len >= 2:
                    for k in range(i, j - 1):
                        for span_len in (2, 3):
                            if k + span_len > j:
                                continue
                            w = "".join(toks[k : k + span_len])
                            if w in stopwords:
                                continue
                            if all(ch in _FUNC_CHARS for ch in w):
                                continue
                            # Do not merge leading/trailing function chars unless common slang suffix "吧/了/子/哥/总/姐".
                            if w[0] in _FUNC_CHARS:
                                continue
                            if w[-1] in _FUNC_CHARS and w[-1] not in ("吧", "了", "子", "哥", "姐"):
                                continue
                            cand_counts[w] += 1
                            cand_docs[w].add(doc_idx)
                            l_tok = toks[k - 1] if k > 0 else "^"
                            r_tok = toks[k + span_len] if (k + span_len) < n else "$"
                            left_ctx[w].add(l_tok)
                            right_ctx[w].add(r_tok)
                i = j

    if not cand_counts or total_chars < 10:
        return frozenset()

    scored: list[tuple[float, str]] = []
    for w, freq in cand_counts.items():
        if freq < min_freq or len(cand_docs[w]) < min_docs:
            continue
        # Require at least some contextual variety so identical copy-paste spam doesn't dominate.
        if len(left_ctx[w]) < 2 and len(right_ctx[w]) < 2 and len(cand_docs[w]) < 4:
            continue
        c_min = min(char_counts[ch] for ch in w)
        cohesion = freq / max(1, c_min)
        prod_p = 1.0
        for ch in w:
            prod_p *= max(1, char_counts[ch]) / total_chars
        pmi = math.log2(max(1e-9, (freq / total_chars) / max(1e-12, prod_p)))
        if cohesion >= 0.28 or pmi >= 3.2:
            scored.append((freq * (1.0 + max(0.0, pmi) * 0.2), w))

    scored.sort(reverse=True)
    return frozenset(w for _, w in scored[:max_words])


def tokenize_spoken(
    text: str,
    stopwords: set[str],
    extra_words: frozenset[str] = frozenset(),
):
    """Yield (normalized_word, start, end) spans across text, emojis, and discovered new words."""
    if not text:
        return
    ensure_chat_lexicon_loaded()
    for kind, seg, seg_start, seg_end in _iter_base_segments(text):
        if kind == "emoji":
            key = normalize_token_key(seg)
            if key and key not in stopwords:
                yield key, seg_start, seg_end
            continue

        # Run jieba on plain text segment, keeping exact offsets.
        raw_toks: list[tuple[str, int, int]] = []
        offset = seg_start
        for tok in jieba.cut(seg):
            t_start = offset
            offset += len(tok)
            raw_toks.append((tok, t_start, offset))

        i = 0
        n = len(raw_toks)
        while i < n:
            # Re-glue shattered single-char CJK runs matching discovered extra_words (longest first).
            if extra_words and _CJK_CHAR_RE.match(raw_toks[i][0]):
                glued = False
                for span_len in (3, 2):
                    if i + span_len <= n and all(_CJK_CHAR_RE.match(raw_toks[i + d][0]) for d in range(span_len)):
                        cand = "".join(raw_toks[i + d][0] for d in range(span_len))
                        if cand in extra_words:
                            yield cand.lower(), raw_toks[i][1], raw_toks[i + span_len - 1][2]
                            i += span_len
                            glued = True
                            break
                if glued:
                    continue

            tok, t_start, _ = raw_toks[i]
            i += 1
            stripped = tok.strip()
            if not stripped:
                continue
            word = stripped.lower()
            if word in stopwords:
                continue
            if word.isdigit():
                # Keep expressive numeric internet slang like 233/555/666.
                if word not in ("233", "2333", "23333", "555", "5555", "666", "6666"):
                    continue
            if len(word) < 2:
                # Allow selected 1-char internet slang tokens like 艹/焯 that belong to variant groups.
                if word not in ("艹", "焯"):
                    continue
            if _ASCII_WORD_RE.match(word) and len(word) == 2 and word not in _SHORT_SLANG_ASCII:
                continue
            lead = len(tok) - len(tok.lstrip())
            yield word, t_start + lead, t_start + lead + len(stripped)


def count_spoken_words(
    texts: Iterable[str],
    stopwords: set[str],
    extra_words: frozenset[str] = frozenset(),
) -> collections.Counter[str]:
    """Fast token counter matching tokenize_spoken semantics without tracking character spans."""
    ensure_chat_lexicon_loaded()
    counts: collections.Counter[str] = collections.Counter()
    has_extra = bool(extra_words)
    cjk_match = _CJK_CHAR_RE.match
    ascii_match = _ASCII_WORD_RE.match
    emoji_search = _EMOJI_UNIT_RE.search
    jieba_cut = jieba.cut
    num_slang = ("233", "2333", "23333", "555", "5555", "666", "6666")
    one_char_slang = ("艹", "焯")

    def _consume_plain(seg: str) -> None:
        if has_extra:
            toks = list(jieba_cut(seg))
            i = 0
            n = len(toks)
            while i < n:
                t0 = toks[i]
                if len(t0) == 1 and cjk_match(t0):
                    glued = False
                    if i + 3 <= n and len(toks[i + 1]) == 1 and len(toks[i + 2]) == 1:
                        cand3 = t0 + toks[i + 1] + toks[i + 2]
                        if cand3 in extra_words:
                            counts[cand3.lower()] += 1
                            i += 3
                            glued = True
                    if not glued and i + 2 <= n and len(toks[i + 1]) == 1:
                        cand2 = t0 + toks[i + 1]
                        if cand2 in extra_words:
                            counts[cand2.lower()] += 1
                            i += 2
                            glued = True
                    if glued:
                        continue
                i += 1
                stripped = t0.strip()
                if not stripped:
                    continue
                word = stripped.lower()
                if word in stopwords:
                    continue
                if word.isdigit() and word not in num_slang:
                    continue
                if len(word) < 2 and word not in one_char_slang:
                    continue
                if len(word) == 2 and ascii_match(word) and word not in _SHORT_SLANG_ASCII:
                    continue
                counts[word] += 1
        else:
            for tok in jieba_cut(seg):
                stripped = tok.strip()
                if not stripped:
                    continue
                word = stripped.lower()
                if word in stopwords:
                    continue
                if word.isdigit() and word not in num_slang:
                    continue
                if len(word) < 2 and word not in one_char_slang:
                    continue
                if len(word) == 2 and ascii_match(word) and word not in _SHORT_SLANG_ASCII:
                    continue
                counts[word] += 1

    for text in texts:
        if not text:
            continue
        if not emoji_search(text):
            _consume_plain(text)
            continue
        for kind, seg, _, _ in _iter_base_segments(text):
            if kind == "emoji":
                key = normalize_token_key(seg)
                if key and key not in stopwords:
                    counts[key] += 1
            else:
                _consume_plain(seg)
    return counts


def build_variant_needle_regex(variants: Iterable[str]) -> re.Pattern[str] | None:
    """Build a fast case-insensitive pre-filter regex that matches any variant (including optional VS16)."""
    parts: list[str] = []
    seen: set[str] = set()
    for v in sorted((normalize_token_key(x) for x in variants), key=len, reverse=True):
        if not v or v in seen:
            continue
        seen.add(v)
        # Allow optional U+FE0F (emoji variation selector) around keycaps and emojis so pre-filter never misses.
        piece = "".join(
            (r"\ufe0f?" if ch == "\ufe0f" else re.escape(ch) + (r"\ufe0f?" if ord(ch) >= 0x2600 else ""))
            for ch in v
        )
        parts.append(piece)
    if not parts:
        return None
    return re.compile("|".join(parts), re.IGNORECASE)


@functools.lru_cache(maxsize=65536)
def _reading_key(token: str) -> str | None:
    """Compute a normalized phonetic key for CJK/emoji slang tokens (or None if unsuitable)."""
    norm = normalize_token_key(token)
    if not norm:
        return None
    if _ASCII_WORD_RE.match(norm):
        return None
    parts: list[str] = []
    pos = 0
    while pos < len(norm):
        m = _EMOJI_UNIT_RE.match(norm, pos)
        if m:
            em = normalize_token_key(m.group(0))
            reading = EMOJI_READINGS.get(em)
            if not reading:
                return None
            parts.append(reading)
            pos = m.end()
            continue
        ch = norm[pos]
        pos += 1
        if ch in EMOJI_READINGS:
            parts.append(EMOJI_READINGS[ch])
        elif _CJK_CHAR_RE.match(ch):
            py = lazy_pinyin(ch)
            if not py or not py[0].isalpha():
                return None
            parts.append(py[0].lower())
        else:
            return None
    if len(parts) < 2 or len(parts) > 4:
        return None
    return " ".join(parts)


def load_variant_rules(conn: sqlite3.Connection) -> dict[str, Any]:
    """Load persisted custom word variant merge/split rules from app_settings."""
    from chat_archive.scheduler import get_setting

    raw = get_setting(conn, VARIANT_RULES_SETTING_KEY, {})
    if not isinstance(raw, dict):
        raw = {}
    custom_groups: list[dict[str, Any]] = []
    for g in raw.get("custom_groups") or []:
        if not isinstance(g, dict):
            continue
        canon = normalize_token_key(str(g.get("canonical") or ""))
        variants = list(dict.fromkeys(
            v for v in (normalize_token_key(str(x or "")) for x in (g.get("variants") or [])) if v
        ))
        if canon and variants:
            if canon not in variants:
                variants.insert(0, canon)
            custom_groups.append({"canonical": canon, "variants": variants})
    unmerged = list(dict.fromkeys(
        v for v in (normalize_token_key(str(x or "")) for x in (raw.get("unmerged") or [])) if v
    ))
    return {"custom_groups": custom_groups, "unmerged": unmerged}


def save_variant_rules(conn: sqlite3.Connection, rules: dict[str, Any]) -> dict[str, Any]:
    """Persist sanitized custom word variant rules to app_settings."""
    from chat_archive.scheduler import set_setting

    cleaned = {
        "custom_groups": [
            {
                "canonical": normalize_token_key(str(g["canonical"])),
                "variants": list(dict.fromkeys(normalize_token_key(str(v)) for v in g["variants"] if str(v).strip())),
            }
            for g in (rules.get("custom_groups") or [])
            if str(g.get("canonical") or "").strip() and g.get("variants")
        ],
        "unmerged": list(dict.fromkeys(normalize_token_key(str(v)) for v in (rules.get("unmerged") or []) if str(v).strip())),
    }
    set_setting(conn, VARIANT_RULES_SETTING_KEY, cleaned)
    return cleaned


def add_custom_variant_merge(
    conn: sqlite3.Connection, canonical: str, variants: list[str]
) -> dict[str, Any]:
    """Merge variants under canonical in persisted custom rules."""
    canon = normalize_token_key(canonical)
    cleaned_vars = [normalize_token_key(v) for v in variants if str(v).strip()]
    if not canon:
        raise ValueError("需要指定代表词")
    if canon not in cleaned_vars:
        cleaned_vars.insert(0, canon)
    if len(cleaned_vars) < 2:
        raise ValueError("至少需要两个不同的词才能合并")

    rules = load_variant_rules(conn)
    unmerged = [v for v in rules["unmerged"] if v not in cleaned_vars]
    new_set = set(cleaned_vars)

    # Merge into any existing group overlapping canonical or variants.
    merged_variants: list[str] = list(cleaned_vars)
    kept_groups: list[dict[str, Any]] = []
    for g in rules["custom_groups"]:
        g_set = set(g["variants"]) | {g["canonical"]}
        if g_set & new_set:
            for v in g["variants"]:
                if v not in merged_variants:
                    merged_variants.append(v)
        else:
            kept_groups.append(g)

    kept_groups.append({"canonical": canon, "variants": merged_variants})
    return save_variant_rules(conn, {"custom_groups": kept_groups, "unmerged": unmerged})


def split_variant_from_group(conn: sqlite3.Connection, variant: str) -> dict[str, Any]:
    """Detach a variant from any built-in, auto, or custom group."""
    target = normalize_token_key(variant)
    if not target:
        raise ValueError("需要指定要拆分的词")
    rules = load_variant_rules(conn)
    kept_groups: list[dict[str, Any]] = []
    for g in rules["custom_groups"]:
        rem = [v for v in g["variants"] if v != target]
        if len(rem) >= 2:
            canon = g["canonical"] if g["canonical"] != target else rem[0]
            kept_groups.append({"canonical": canon, "variants": rem})
    unmerged = list(dict.fromkeys([*rules["unmerged"], target]))
    return save_variant_rules(conn, {"custom_groups": kept_groups, "unmerged": unmerged})


def build_variant_resolver(
    word_counts: collections.Counter[str],
    rules: dict[str, Any] | None = None,
    discovered_words: frozenset[str] = frozenset(),
) -> tuple[dict[str, str], dict[str, list[str]]]:
    """Build (token -> group_key, group_key -> list_of_variants_present_or_known).

    Precedence:
    1. User `unmerged` opt-outs are never grouped with anything else.
    2. User `custom_groups` override built-ins.
    3. `BUILTIN_VARIANT_GROUPS` cover curated slang/homophone/meme/emoji groups.
    4. Safe pinyin/emoji auto-grouping clusters remaining corpus slang/emoji homophones
       without merging unrelated standard Chinese dictionary words.
    """
    ensure_chat_lexicon_loaded()
    rules = rules or {"custom_groups": [], "unmerged": []}
    unmerged = set(rules.get("unmerged") or [])

    token_to_group: dict[str, str] = {}
    group_members: dict[str, list[str]] = {}

    def register_group(preferred_canon: str, members: list[str]) -> None:
        valid = [m for m in dict.fromkeys(normalize_token_key(x) for x in members) if m and m not in unmerged]
        if len(valid) < 2:
            return
        # Avoid stealing tokens already claimed by higher-priority rules.
        free = [m for m in valid if m not in token_to_group]
        if len(free) < 2:
            return
        # Pick preferred canonical if present, else highest-frequency observed non-emoji variant.
        present = [m for m in free if word_counts.get(m, 0) > 0]
        if present:
            non_emoji = [m for m in present if not _has_emoji(m)]
            pool = non_emoji or present
            canon = max(pool, key=lambda m: (word_counts.get(m, 0), m == preferred_canon))
        else:
            canon = preferred_canon if preferred_canon in free else free[0]
        group_members[canon] = free
        for m in free:
            token_to_group[m] = canon

    # 1) Custom / AI-confirmed user groups first
    for g in rules.get("custom_groups") or []:
        register_group(g["canonical"], g["variants"])

    # 2) Built-in curated slang / meme / emoji groups
    for canon, variants in BUILTIN_VARIANT_GROUPS:
        register_group(normalize_token_key(canon), variants)

    # 3) Safe generic pinyin + emoji-reading auto-grouping for observed corpus tokens
    by_pinyin: dict[str, list[str]] = collections.defaultdict(list)
    for tok, cnt in word_counts.items():
        if cnt <= 0 or tok in token_to_group or tok in unmerged:
            continue
        pk = _reading_key(tok)
        if pk:
            by_pinyin[pk].append(tok)

    for pk, toks in by_pinyin.items():
        if len(toks) < 2:
            continue
        # Only auto-cluster when at least one token is slang/non-standard/emoji,
        # so standard dictionary homophones (e.g. 公式 vs 攻势) are never conflated.
        slang_like = [t for t in toks if _has_emoji(t) or t in discovered_words or not _is_standard_dict_word(t)]
        if not slang_like:
            continue
        # Do not drag two unrelated high-frequency standard words together.
        std_words = [t for t in toks if t not in slang_like]
        if len(std_words) > 1:
            # Keep only the slang-like variants grouped among themselves.
            if len(slang_like) >= 2:
                register_group(slang_like[0], slang_like)
            continue
        register_group(toks[0], toks)

    return token_to_group, group_members


def aggregate_top_words(
    word_counts: collections.Counter[str],
    *,
    merge_variants: bool = False,
    rules: dict[str, Any] | None = None,
    discovered_words: frozenset[str] = frozenset(),
    limit: int = 100,
) -> list[dict[str, Any]]:
    """Aggregate raw token counts into ranked top_words (optionally merged by variant groups)."""
    if not merge_variants:
        return [{"word": w, "count": int(c)} for w, c in word_counts.most_common(limit)]

    token_to_group, _ = build_variant_resolver(word_counts, rules=rules, discovered_words=discovered_words)
    grouped_totals: collections.Counter[str] = collections.Counter()
    grouped_breakdown: dict[str, collections.Counter[str]] = collections.defaultdict(collections.Counter)

    for tok, cnt in word_counts.items():
        if cnt <= 0:
            continue
        canon = token_to_group.get(tok, tok)
        grouped_totals[canon] += cnt
        grouped_breakdown[canon][tok] += cnt

    result: list[dict[str, Any]] = []
    for canon, total in grouped_totals.most_common(limit):
        bd = grouped_breakdown[canon]
        variants = [{"word": w, "count": int(c)} for w, c in bd.most_common()]
        item: dict[str, Any] = {"word": canon, "count": int(total)}
        if len(variants) > 1:
            item["variants"] = variants
        result.append(item)
    return result


def resolve_lookup_variants(
    term: str,
    word_counts: collections.Counter[str],
    *,
    merge_variants: bool = False,
    rules: dict[str, Any] | None = None,
    discovered_words: frozenset[str] = frozenset(),
) -> list[str]:
    """Return the normalized token list to match for a word-usage lookup."""
    norm = normalize_token_key(term)
    if not norm:
        return []
    if not merge_variants:
        return [norm]
    rules = rules or {"custom_groups": [], "unmerged": []}
    if norm in set(rules.get("unmerged") or []):
        return [norm]

    # Include norm in a copy of counts so built-in/custom groups resolve even if user searched
    # an alias that has 0 direct hits while its sibling variants do have hits.
    probe_counts = collections.Counter(word_counts)
    probe_counts[norm] += 1
    token_to_group, group_members = build_variant_resolver(
        probe_counts, rules=rules, discovered_words=discovered_words
    )
    canon = token_to_group.get(norm)
    if canon and canon in group_members:
        return list(dict.fromkeys(group_members[canon]))
    return [norm]


def suggest_variants_with_ai(
    conn: sqlite3.Connection,
    words: list[str],
    *,
    confirm_token: str | None = None,
) -> dict[str, Any]:
    """Ask the configured AI endpoint to cluster ONLY a top word list (zero chat bodies)."""
    from chat_archive.ai_engine import (
        AiDisabledError,
        AiProviderError,
        CloudConfirmationRequiredError,
        _PENDING_CLOUD_CONFIRMATIONS,
        get_ai_config,
        sha256_text,
    )
    import secrets
    import time

    cfg = get_ai_config(conn)
    if not cfg.get("enabled"):
        raise AiDisabledError("AI 尚未启用，请先在 AI 页面完成配置")

    clean_words = list(dict.fromkeys(normalize_token_key(w) for w in words if str(w).strip()))[:200]
    if len(clean_words) < 2:
        return {"suggestions": [], "word_count": len(clean_words)}

    prompt_text = (
        "你是中文互联网群聊黑话、谐音、缩写与表情通假专家。\n"
        "请从下面这组高频词列表中，把表达相同含义的谐音词、拼音缩写、网络梗通假词（如 坤/困/🐔 通假 鸡）"
        "和表情变体归为同一组。\n"
        "规则：\n"
        "1. 只返回确实表达同一含义的分组，每个分组至少包含 2 个词，且所有词都必须严格来自输入列表。\n"
        "2. 不要把意思不同的同音词或只是话题相关的普通词混到一起。\n"
        "3. 只输出严格 JSON 数组，不要输出任何额外文字，格式为：\n"
        '[{"canonical":"代表词","variants":["词1","词2"],"reason":"简短原因"}]\n\n'
        "词表：\n" + "、".join(clean_words)
    )
    payload_hash = sha256_text(prompt_text)

    if cfg["provider_mode"] == "cloud":
        now = time.time()
        if not confirm_token:
            tok = secrets.token_urlsafe(24)
            _PENDING_CLOUD_CONFIRMATIONS[tok] = {
                "payload_sha256": payload_hash,
                "expires_at": now + 600,
                "used": False,
            }
            return {
                "needs_confirmation": True,
                "confirm_token": tok,
                "word_count": len(clean_words),
                "preview_words": clean_words[:40],
                "model": cfg.get("cloud_model") or "",
            }
        rec = _PENDING_CLOUD_CONFIRMATIONS.get(confirm_token)
        if not rec or rec["used"] or rec["expires_at"] < now or rec["payload_sha256"] != payload_hash:
            raise CloudConfirmationRequiredError("确认令牌已失效，请重新预览确认")
        rec["used"] = True
        base_url = str(cfg.get("cloud_base_url") or "").rstrip("/")
        model = str(cfg.get("cloud_model") or "")
        api_key = str(cfg.get("cloud_api_key") or "")
    else:
        base_url = str(cfg.get("local_base_url") or "").rstrip("/")
        model = str(cfg.get("local_model") or "")
        api_key = ""

    if not base_url or not model:
        raise AiProviderError("AI 端点或模型名称未配置")

    body = json.dumps({
        "model": model,
        "temperature": 0.1,
        "messages": [
            {"role": "system", "content": "只输出有效 JSON 数组，不要输出 Markdown 围栏或多余说明。"},
            {"role": "user", "content": prompt_text},
        ],
    }).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    req = urllib.request.Request(f"{base_url}/chat/completions", data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=float(cfg.get("timeout_sec") or 60.0)) as resp:
            raw_resp = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise AiProviderError(f"AI 词表归类请求失败: {exc}") from exc

    content = ""
    try:
        content = str(raw_resp["choices"][0]["message"]["content"] or "").strip()
    except (KeyError, IndexError, TypeError) as exc:
        raise AiProviderError("AI 响应格式无效") from exc

    # Extract JSON array even if wrapped in code fences.
    m = re.search(r"\[[\s\S]*\]", content)
    if not m:
        return {"suggestions": [], "word_count": len(clean_words)}
    try:
        parsed = json.loads(m.group(0))
    except json.JSONDecodeError:
        return {"suggestions": [], "word_count": len(clean_words)}

    allowed = set(clean_words)
    suggestions: list[dict[str, Any]] = []
    if isinstance(parsed, list):
        for item in parsed:
            if not isinstance(item, dict):
                continue
            vars_list = list(dict.fromkeys(
                normalize_token_key(str(v))
                for v in (item.get("variants") or [])
                if normalize_token_key(str(v)) in allowed
            ))
            if len(vars_list) < 2:
                continue
            canon = normalize_token_key(str(item.get("canonical") or ""))
            if canon not in vars_list:
                canon = vars_list[0]
            suggestions.append({
                "canonical": canon,
                "variants": vars_list,
                "reason": str(item.get("reason") or "")[:80],
            })
    return {"suggestions": suggestions, "word_count": len(clean_words)}
