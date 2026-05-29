"""SKK/skk-smart コアライブラリ

simulate.py および batch_learn.py が共有するコアロジック。
辞書パーサー・トークン抽出・スコアリング・Simulator・alist エクスポートを提供する。
"""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field


# ============================================================
# 1. SKK辞書パーサー
# ============================================================

# 有効な midasi: ひらがな列（名詞）または ひらがな列 + 小文字1文字（送り仮名動詞・形容詞）
_VALID_MIDASI_RE = re.compile(r"^[ぁ-ゖ]+[a-z]?$")

# ひらがな → SKK 送り仮名ローマ字先頭文字マッピング
_HIRA_TO_ROMAJI_FIRST: dict[str, str] = {
    'あ': 'a', 'い': 'i', 'う': 'u', 'え': 'e', 'お': 'o',
    'か': 'k', 'き': 'k', 'く': 'k', 'け': 'k', 'こ': 'k',
    'さ': 's', 'し': 's', 'す': 's', 'せ': 's', 'そ': 's',
    'た': 't', 'ち': 't', 'つ': 't', 'て': 't', 'と': 't',
    'な': 'n', 'に': 'n', 'ぬ': 'n', 'ね': 'n', 'の': 'n',
    'は': 'h', 'ひ': 'h', 'ふ': 'h', 'へ': 'h', 'ほ': 'h',
    'ま': 'm', 'み': 'm', 'む': 'm', 'め': 'm', 'も': 'm',
    'や': 'y', 'ゆ': 'y', 'よ': 'y',
    'ら': 'r', 'り': 'r', 'る': 'r', 'れ': 'r', 'ろ': 'r',
    'わ': 'w', 'を': 'w', 'ん': 'n',
    'が': 'g', 'ぎ': 'g', 'ぐ': 'g', 'げ': 'g', 'ご': 'g',
    'ざ': 'z', 'じ': 'z', 'ず': 'z', 'ぜ': 'z', 'ぞ': 'z',
    'だ': 'd', 'ぢ': 'd', 'づ': 'd', 'で': 'd', 'ど': 'd',
    'ば': 'b', 'び': 'b', 'ぶ': 'b', 'べ': 'b', 'ぼ': 'b',
    'ぱ': 'p', 'ぴ': 'p', 'ぷ': 'p', 'ぺ': 'p', 'ぽ': 'p',
    'っ': 't',  # 連用タ接続（走った等）
}


def parse_skk_line(line: str) -> tuple[str, list[str]] | None:
    """SKK辞書の1行を解析して (midasi, candidates) を返す。
    コメント行・空行・不正な midasi は None を返す。
    名詞エントリ（ひらがなのみ）と送り仮名エントリ（ひらがな+小文字）を受け入れる。
    """
    line = line.rstrip("\n")
    if not line or line.startswith(";"):
        return None

    # 形式: "midasi /cand1/cand2/..."
    sep = line.find(" /")
    if sep == -1:
        return None

    midasi = line[:sep]
    # ひらがな（+任意の送り仮名ローマ字）以外の midasi はスキップ
    if not _VALID_MIDASI_RE.match(midasi):
        return None

    cand_part = line[sep + 2:]  # leading "/" を除く
    if cand_part.endswith("/"):
        cand_part = cand_part[:-1]

    candidates = []
    for raw in cand_part.split("/"):
        raw = raw.strip()
        if not raw:
            continue
        # アノテーション除去: "弘化;年号(1844-1848)" → "弘化"
        c = raw.split(";", 1)[0]
        if c:
            candidates.append(c)

    if not candidates:
        return None

    return midasi, candidates


def load_jisyo(path: str) -> dict[str, list[str]]:
    """SKK辞書ファイルを読み込み {midasi: [candidates...]} を返す。"""
    jisyo: dict[str, list[str]] = {}
    with open(path, encoding="euc-jp", errors="replace") as f:
        for line in f:
            result = parse_skk_line(line)
            if result is None:
                continue
            midasi, cands = result
            if midasi not in jisyo:
                jisyo[midasi] = cands
    return jisyo


# ============================================================
# 2. カタカナ→ひらがな変換
# ============================================================

def kata_to_hira(text: str) -> str:
    """カタカナをひらがなに変換する。それ以外の文字はそのまま返す。"""
    result = []
    for ch in text:
        code = ord(ch)
        # カタカナ: U+30A1–U+30F6 → ひらがな: U+3041–U+3096
        if 0x30A1 <= code <= 0x30F6:
            result.append(chr(code - 0x60))
        else:
            result.append(ch)
    return "".join(result)


# ============================================================
# 3. トークンフィルター（Janome を使って漢字含む語を抽出）
# ============================================================

_KANJI_RE = re.compile(r"[一-鿿㐀-䶿豈-﫿]")
_HIRAGANA_RE = re.compile(r"^[ぁ-ゖ]+$")

# スキップする品詞細分類（名詞用）
_SKIP_SUBCATEGORY = {"数", "接続助詞", "接尾", "特殊"}


def _has_kanji(text: str) -> bool:
    return bool(_KANJI_RE.search(text))


def surface_to_okurigana_midasi(surface: str, reading_hiragana: str) -> str | None:
    """動詞・形容詞の表層形と読み（ひらがな）から SKK 送り仮名 midasi を生成する。

    例: ("走る", "はしる") → "はしr"
        ("大きい", "おおきい") → "おおk"
        ("収まる", "おさまる") → "おさm"

    送り仮名なし（名詞等）や変換できない場合は None を返す。
    """
    kanji_end = 0
    for ch in surface:
        if _KANJI_RE.search(ch):
            kanji_end += 1
        else:
            break
    if kanji_end == 0 or kanji_end == len(surface):
        return None
    okurigana = surface[kanji_end:]
    if not _HIRAGANA_RE.match(okurigana):
        return None  # 複合語（漢字とひらがなが交互）等はスキップ
    if len(reading_hiragana) <= len(okurigana):
        return None
    stem_reading = reading_hiragana[:-len(okurigana)]
    if not stem_reading:
        return None
    romaji_char = _HIRA_TO_ROMAJI_FIRST.get(okurigana[0])
    if not romaji_char:
        return None
    return stem_reading + romaji_char


def extract_tokens(text: str) -> list[tuple[str, str]]:
    """テキストから (SKK midasi, 正解候補) のリストを返す。

    名詞（漢字含む）: (ひらがな読み, 表層形)
    動詞・形容詞（漢字含む）: (送り仮名 midasi, 漢字語幹)  例: ("はしr", "走")
    """
    from janome.tokenizer import Tokenizer  # type: ignore

    t = Tokenizer()
    tokens = []
    for tok in t.tokenize(text):
        surface = tok.surface
        if not _has_kanji(surface):
            continue

        pos_parts = tok.part_of_speech.split(",")
        pos0 = pos_parts[0]
        pos1 = pos_parts[1] if len(pos_parts) > 1 else ""

        reading_raw = tok.reading
        if not reading_raw or reading_raw == "*":
            continue
        reading = kata_to_hira(reading_raw)

        if pos0 == "名詞":
            if pos1 in _SKIP_SUBCATEGORY:
                continue
            tokens.append((reading, surface))

        elif pos0 in ("動詞", "形容詞"):
            midasi = surface_to_okurigana_midasi(surface, reading)
            if midasi is None:
                continue
            kanji_end = 0
            for ch in surface:
                if _KANJI_RE.search(ch):
                    kanji_end += 1
                else:
                    break
            tokens.append((midasi, surface[:kanji_end]))

    return tokens


# ============================================================
# 4. 距離計算
# ============================================================

def candidate_distance(correct: str, candidates: list[str]) -> int | None:
    """candidates 中の correct の 0-based インデックスを返す。見つからなければ None。"""
    try:
        return candidates.index(correct)
    except ValueError:
        return None


# ============================================================
# 5. スコアリング
# ============================================================

def compute_learned_scores(
    candidates: list[str],
    context_words: list[str],
    entries: list[tuple[list[str], str]],
    max_entries: int = 30,
) -> dict[str, float]:
    """学習データ（alist）に基づくスコアを返す。

    各エントリの文脈語と current context_words のオーバーラップ数を累積する。
    skk-smart.el の skk-smart--compute-scores に相当。
    """
    scores = {c: 0.0 for c in candidates}
    if not entries or not context_words:
        return scores

    ctx_set = set(context_words)
    for entry_ctx, entry_word in entries[:max_entries]:
        overlap = sum(1 for w in entry_ctx if w in ctx_set)
        if overlap > 0 and entry_word in scores:
            scores[entry_word] += overlap
    return scores


def compute_jisyo_scores(candidates: list[str]) -> dict[str, float]:
    """辞書位置 prior スコア: 1/(i+1) を返す。

    skk-smart.el の skk-smart--compute-jisyo-scores に相当。
    """
    return {c: 1.0 / (i + 1) for i, c in enumerate(candidates)}


def rerank(candidates: list[str], scores: dict[str, float]) -> list[str]:
    """候補をスコア降順に安定ソートして返す（同点は元の順序を維持）。

    skk-smart.el の skk-smart--rerank に相当。
    """
    indexed = [(c, scores.get(c, 0.0), i) for i, c in enumerate(candidates)]
    indexed.sort(key=lambda x: (-x[1], x[2]))
    return [c for c, _, _ in indexed]


# ============================================================
# SQLite コーパスルックアップ
# ============================================================

class SqliteLookup:
    """skk-cooccurrence SQLite の共起スコアを返す。"""

    def __init__(self, path: str) -> None:
        self._conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        self._conn.execute("PRAGMA mmap_size=268435456;")

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "SqliteLookup":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def batch_score(
        self,
        candidates: list[str],
        context_words: list[str],
    ) -> dict[str, float]:
        """candidates × context_words の SUM(score) を1クエリで返す。"""
        if not candidates or not context_words:
            return {c: 0.0 for c in candidates}

        ph_c = ",".join("?" * len(candidates))
        ph_w = ",".join("?" * len(context_words))
        sql = (
            f"SELECT candidate, SUM(score) FROM cooccurrence"
            f" WHERE candidate IN ({ph_c}) AND context_word IN ({ph_w})"
            f" GROUP BY candidate"
        )
        rows = self._conn.execute(sql, candidates + context_words).fetchall()
        result = {c: 0.0 for c in candidates}
        for cand, total in rows:
            if cand in result:
                result[cand] = float(total)
        return result


# ============================================================
# 6. Simulator
# ============================================================

@dataclass
class ConversionResult:
    midasi: str
    correct: str
    n_cands: int
    dist_baseline: int | None
    dist_smart: int | None
    context_words: list[str]
    prev_words: list[str]
    top_candidates: list[str] = field(default_factory=list)


@dataclass
class SimResult:
    conversions: list[ConversionResult] = field(default_factory=list)

    @property
    def n_conversions(self) -> int:
        return len(self.conversions)

    @property
    def total_distance(self) -> int:
        return sum(c.dist_smart for c in self.conversions if c.dist_smart is not None)

    @property
    def total_baseline(self) -> int:
        return sum(c.dist_baseline for c in self.conversions if c.dist_baseline is not None)

    @property
    def n_found(self) -> int:
        return sum(1 for c in self.conversions if c.dist_baseline is not None)

    @property
    def n_first_baseline(self) -> int:
        return sum(1 for c in self.conversions if c.dist_baseline == 0)

    @property
    def n_first_smart(self) -> int:
        return sum(1 for c in self.conversions if c.dist_smart == 0)


class StandardSKKSimulator:
    """標準 ddskk のユーザ辞書学習をシミュレート。

    確定した候補を個人辞書の先頭に移動する（move-to-front）。
    """

    def __init__(self, jisyo: dict[str, list[str]]) -> None:
        self._jisyo = jisyo
        self._personal: dict[str, list[str]] = {}

    def _candidates(self, midasi: str) -> list[str] | None:
        return self._personal.get(midasi) or self._jisyo.get(midasi)

    def _confirm(self, midasi: str, word: str) -> None:
        cands = list(self._candidates(midasi) or [])
        if word in cands:
            cands.remove(word)
        cands.insert(0, word)
        self._personal[midasi] = cands

    def simulate_tokens(
        self,
        tokens: list[tuple[str, str]],
    ) -> SimResult:
        result = SimResult()
        for midasi, correct in tokens:
            cands_orig     = self._jisyo.get(midasi)
            cands_personal = self._candidates(midasi)
            if not cands_orig:
                continue
            dist_baseline = candidate_distance(correct, cands_orig)
            dist_personal = candidate_distance(correct, cands_personal)
            result.conversions.append(ConversionResult(
                midasi=midasi,
                correct=correct,
                n_cands=len(cands_orig),
                dist_baseline=dist_baseline,
                dist_smart=dist_personal,
                context_words=[],
                prev_words=[],
                top_candidates=cands_orig[:3],
            ))
            self._confirm(midasi, correct)
        return result


class Simulator:
    """DDSKK シミュレーター。

    jisyo: {midasi: [candidates...]} の辞書（インメモリ or ファイルから読み込み）
    sqlite_path: skk-smart コーパス SQLite ファイルパス（None でコーパスなし）
    """

    LEARNED_WEIGHT = 1.0
    CORPUS_WEIGHT = 0.0001
    JISYO_WEIGHT = 0.3
    PREV_SENTENCE_WEIGHT = 0.3
    MAX_CONTEXT_WORDS = 10
    MAX_CORPUS_CONTEXT_WORDS = 5
    MAX_PREV_CORPUS_WORDS = 3
    MAX_ENTRIES_PER_MIDASI = 30

    def __init__(
        self,
        jisyo: dict[str, list[str]],
        sqlite_path: str | None,
        corpus_weight: float | None = None,
        use_move_to_front: bool = False,
        max_entries: int | None = None,
        learn_threshold: int = 0,
        conservative: bool = False,
        context_size: int | None = None,
        use_prev_sentence: bool = False,
    ) -> None:
        self._jisyo = jisyo
        self._db = SqliteLookup(sqlite_path) if sqlite_path else None
        if corpus_weight is not None:
            self.CORPUS_WEIGHT = corpus_weight
        if max_entries is not None:
            self.MAX_ENTRIES_PER_MIDASI = max_entries
        self._learn_threshold = learn_threshold
        self._alist: dict[str, list[tuple[list[str], str]]] = {}
        self._use_move_to_front = use_move_to_front
        self._personal: dict[str, list[str]] = {}
        self._conservative = conservative
        self._context_size = context_size if context_size is not None else self.MAX_CONTEXT_WORDS
        self._use_prev_sentence = use_prev_sentence

    @property
    def alist_size(self) -> int:
        return sum(len(v) for v in self._alist.values())

    def close(self) -> None:
        if self._db:
            self._db.close()

    def __enter__(self) -> "Simulator":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _mtf_candidates(self, midasi: str) -> list[str] | None:
        if self._use_move_to_front:
            return self._personal.get(midasi) or self._jisyo.get(midasi)
        return self._jisyo.get(midasi)

    def _move_to_front(self, midasi: str, word: str) -> None:
        cands = list(self._personal.get(midasi) or self._jisyo.get(midasi) or [])
        if word in cands:
            cands.remove(word)
        cands.insert(0, word)
        self._personal[midasi] = cands

    def load_alist(self, alist: dict[str, list[tuple[list[str], str]]]) -> None:
        """alist を丸ごと置き換える（ウォームスタート用）。"""
        import copy
        self._alist = copy.deepcopy(alist)

    def load_personal(self, personal: dict[str, list[str]]) -> None:
        """個人辞書を丸ごと置き換える（ウォームスタート用）。"""
        import copy
        self._personal = copy.deepcopy(personal)

    def snapshot(self) -> tuple[dict[str, list[tuple[list[str], str]]], dict[str, list[str]]]:
        """現在の _alist と _personal のディープコピーを返す。"""
        import copy
        return copy.deepcopy(self._alist), copy.deepcopy(self._personal)

    def _get_entries(self, midasi: str) -> list[tuple[list[str], str]]:
        return self._alist.get(midasi, [])

    def _add_entry(self, midasi: str, context_words: list[str], word: str) -> None:
        """学習データに確定記録を追加する（skk-smart--add-entry に相当）。"""
        entries = self._alist.setdefault(midasi, [])
        entries.insert(0, (context_words, word))
        if len(entries) > self.MAX_ENTRIES_PER_MIDASI:
            entries.pop()

    def _compute_combined_scores(
        self,
        candidates: list[str],
        current_words: list[str],
        prev_words: list[str],
        entries: list[tuple[list[str], str]],
    ) -> dict[str, float]:
        """combined score を計算する（skk-smart--compute-combined-scores に相当）。"""
        lw = self.LEARNED_WEIGHT
        cw = self.CORPUS_WEIGHT
        jw = self.JISYO_WEIGHT
        pw = self.PREV_SENTENCE_WEIGHT

        cur_corpus_words = current_words[-self.MAX_CORPUS_CONTEXT_WORDS:] if current_words else []
        prv_corpus_words = prev_words[-self.MAX_PREV_CORPUS_WORDS:] if prev_words else []

        cur_learned = compute_learned_scores(candidates, current_words, entries)
        prv_learned = compute_learned_scores(candidates, prev_words, entries) if prev_words else {}

        if self._db:
            cur_corpus = self._db.batch_score(candidates, cur_corpus_words)
            prv_corpus = self._db.batch_score(candidates, prv_corpus_words) if prv_corpus_words else {}
        else:
            cur_corpus = {c: 0.0 for c in candidates}
            prv_corpus = {}

        jisyo_scores = compute_jisyo_scores(candidates)

        final: dict[str, float] = {}
        for c in candidates:
            cl = cur_learned.get(c, 0.0)
            cc = cur_corpus.get(c, 0.0)
            pl = prv_learned.get(c, 0.0)
            pc = prv_corpus.get(c, 0.0)
            j = jisyo_scores.get(c, 0.0)
            final[c] = lw * (cl + pw * pl) + cw * (cc + pw * pc) + jw * j
        return final

    def simulate_tokens(
        self,
        tokens: list[tuple[str, str]],
        use_smart: bool,
        prev_sentence_words: list[str] | None = None,
    ) -> SimResult:
        """(midasi, correct) トークン列をシミュレートし SimResult を返す。"""
        result = SimResult()
        current_context: list[str] = []
        prev_context: list[str] = list(prev_sentence_words or [])[-self.MAX_CONTEXT_WORDS:]

        for midasi, correct in tokens:
            orig_candidates = self._jisyo.get(midasi)
            if not orig_candidates:
                continue

            candidates = self._mtf_candidates(midasi) or orig_candidates
            dist_baseline = candidate_distance(correct, orig_candidates)

            if use_smart and self._conservative:
                if self._use_prev_sentence:
                    ctx = (prev_context + current_context)[-self._context_size:]
                else:
                    ctx = current_context[-self._context_size:]
                entries = self._get_entries(midasi)
                scores = compute_learned_scores(candidates, ctx, entries)
                best_c = max(candidates, key=lambda c: scores.get(c, 0.0))
                if scores.get(best_c, 0.0) > 0 and best_c != candidates[0]:
                    reranked = [best_c] + [c for c in candidates if c != best_c]
                    dist_smart = candidate_distance(correct, reranked)
                else:
                    dist_smart = candidate_distance(correct, candidates)
            elif use_smart:
                ctx = current_context[-self.MAX_CONTEXT_WORDS:]
                entries = self._get_entries(midasi)
                scores = self._compute_combined_scores(candidates, ctx, prev_context, entries)
                reranked = rerank(candidates, scores)
                dist_smart = candidate_distance(correct, reranked)
            else:
                dist_smart = dist_baseline

            result.conversions.append(
                ConversionResult(
                    midasi=midasi,
                    correct=correct,
                    n_cands=len(orig_candidates),
                    dist_baseline=dist_baseline,
                    dist_smart=dist_smart,
                    context_words=list(current_context[-self._context_size if self._conservative else -self.MAX_CONTEXT_WORDS:]),
                    prev_words=list(prev_context[-self.MAX_CONTEXT_WORDS:]),
                    top_candidates=orig_candidates[:3],
                )
            )

            if use_smart:
                learn_dist = dist_smart if dist_smart is not None else 0
                if learn_dist >= self._learn_threshold:
                    ctx_window = self._context_size if self._conservative else self.MAX_CONTEXT_WORDS
                    self._add_entry(midasi, current_context[-ctx_window:], correct)
            if self._use_move_to_front:
                self._move_to_front(midasi, correct)

            if _has_kanji(correct):
                current_context.append(correct)

        return result

    def simulate_text(self, text: str, use_smart: bool) -> SimResult:
        """テキスト全体を文ごとに処理してシミュレートする。"""
        sentences = _split_sentences(text)
        prev_words: list[str] = []
        combined = SimResult()

        for sentence in sentences:
            tokens = extract_tokens(sentence)
            result = self.simulate_tokens(tokens, use_smart, prev_sentence_words=prev_words)
            combined.conversions.extend(result.conversions)
            prev_words = [c.correct for c in result.conversions if _has_kanji(c.correct)]

        return combined


def _split_sentences(text: str) -> list[str]:
    """テキストを文境界（。！？改行）で分割する。"""
    parts = re.split(r"(?<=[。！？\n])", text)
    return [p for p in parts if p.strip()]


# ============================================================
# alist エクスポート
# ============================================================

def _elisp_str(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def export_alist_elisp(
    alist: dict[str, list[tuple[list[str], str]]],
) -> tuple[str, int, int]:
    """alist を skk-smart-save 互換の Emacs Lisp 形式（prin1 表現）に変換する。

    空コンテキストエントリ（文脈語なし）はスコアリングに寄与しないため除外する。

    出力形式:
      (("midasi" . ((("ctx1" "ctx2") . "word") ...)) ...)

    戻り値: (elisp文字列, 出力エントリ数, 除外エントリ数)
    """
    parts: list[str] = []
    n_exported = 0
    n_dropped = 0
    for midasi, entries in alist.items():
        entry_strs = []
        for ctx_words, word in entries:
            if not ctx_words:
                n_dropped += 1
                continue
            ctx = "(" + " ".join(_elisp_str(w) for w in ctx_words) + ")"
            entry_strs.append(f"({ctx} . {_elisp_str(word)})")
            n_exported += 1
        if entry_strs:
            entries_joined = " ".join(entry_strs)
            parts.append(f"({_elisp_str(midasi)} . ({entries_joined}))")
    elisp = "(" + "\n ".join(parts) + ")\n"
    return elisp, n_exported, n_dropped
