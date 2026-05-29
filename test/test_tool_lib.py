"""tool_lib.py の単体テスト (pytest / TDD)"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "tools"))

from tool_lib import (
    parse_skk_line,
    kata_to_hira,
    surface_to_okurigana_midasi,
    candidate_distance,
    compute_learned_scores,
    rerank,
    _split_sentences,
    export_alist_elisp,
    _elisp_str,
)


# ============================================================
# 1. parse_skk_line
# ============================================================

class TestParseSkkLine:
    def test_noun_entry(self):
        assert parse_skk_line("こうか /効果/高価/降下/\n") == ("こうか", ["効果", "高価", "降下"])

    def test_okurigana_entry(self):
        assert parse_skk_line("はしr /走/\n") == ("はしr", ["走"])

    def test_comment_line(self):
        assert parse_skk_line(";; okuri-nasi entries.\n") is None

    def test_empty_line(self):
        assert parse_skk_line("") is None

    def test_kanji_midasi_skipped(self):
        assert parse_skk_line("効果 /こうか/\n") is None

    def test_annotation_stripped(self):
        midasi, cands = parse_skk_line("こうか /効果;注釈/高価/\n")
        assert cands == ["効果", "高価"]

    def test_no_candidates_returns_none(self):
        assert parse_skk_line("こうか //\n") is None

    def test_no_separator_returns_none(self):
        assert parse_skk_line("こうか効果\n") is None

    def test_trailing_slash_stripped(self):
        midasi, cands = parse_skk_line("てんき /天気/\n")
        assert "天気" in cands
        assert all("/" not in c for c in cands)

    def test_uppercase_romaji_midasi_skipped(self):
        # 大文字ローマ字は送り仮名 midasi として無効
        assert parse_skk_line("はしR /走/\n") is None


# ============================================================
# 2. kata_to_hira
# ============================================================

class TestKataToHira:
    def test_basic_katakana(self):
        assert kata_to_hira("コンテナ") == "こんてな"

    def test_non_katakana_unchanged(self):
        assert kata_to_hira("ABC") == "ABC"

    def test_mixed(self):
        result = kata_to_hira("テスト123")
        assert result == "てすと123"

    def test_empty(self):
        assert kata_to_hira("") == ""

    def test_hiragana_unchanged(self):
        assert kata_to_hira("てすと") == "てすと"


# ============================================================
# 3. surface_to_okurigana_midasi
# ============================================================

class TestSurfaceToOkuriganaMidasi:
    def test_verb_ru(self):
        assert surface_to_okurigana_midasi("走る", "はしる") == "はしr"

    def test_adjective_i(self):
        assert surface_to_okurigana_midasi("大きい", "おおきい") == "おおk"

    def test_verb_maru(self):
        assert surface_to_okurigana_midasi("収まる", "おさまる") == "おさm"

    def test_noun_returns_none(self):
        # 送り仮名なし → None
        assert surface_to_okurigana_midasi("効果", "こうか") is None

    def test_all_kanji_returns_none(self):
        # 全漢字 → None
        assert surface_to_okurigana_midasi("走", "はし") is None

    def test_reading_too_short_returns_none(self):
        # 読みが送り仮名以下の長さ → None
        assert surface_to_okurigana_midasi("走る", "る") is None

    def test_non_hiragana_okurigana_returns_none(self):
        # 送り仮名がひらがなでない（カタカナ混在など）
        assert surface_to_okurigana_midasi("走ル", "はしる") is None

    def test_verb_su(self):
        assert surface_to_okurigana_midasi("話す", "はなす") == "はなs"

    def test_verb_ku(self):
        assert surface_to_okurigana_midasi("書く", "かく") == "かk"


# ============================================================
# 4. candidate_distance
# ============================================================

class TestCandidateDistance:
    def test_first_candidate(self):
        assert candidate_distance("効果", ["効果", "高価", "降下"]) == 0

    def test_second_candidate(self):
        assert candidate_distance("高価", ["効果", "高価", "降下"]) == 1

    def test_last_candidate(self):
        assert candidate_distance("降下", ["効果", "高価", "降下"]) == 2

    def test_not_found_returns_none(self):
        assert candidate_distance("存在しない", ["効果", "高価"]) is None

    def test_empty_candidates_returns_none(self):
        assert candidate_distance("効果", []) is None


# ============================================================
# 5. compute_learned_scores
# ============================================================

class TestComputeLearnedScores:
    def test_empty_entries_all_zero(self):
        scores = compute_learned_scores(["効果", "高価"], ["政策"], [])
        assert scores == {"効果": 0.0, "高価": 0.0}

    def test_empty_context_all_zero(self):
        entries = [(["政策"], "効果")]
        scores = compute_learned_scores(["効果", "高価"], [], entries)
        assert scores == {"効果": 0.0, "高価": 0.0}

    def test_overlap_increments_score(self):
        entries = [(["政策", "経済"], "効果")]
        scores = compute_learned_scores(["効果", "高価"], ["政策"], entries)
        assert scores["効果"] == 1.0
        assert scores["高価"] == 0.0

    def test_accumulates_across_entries(self):
        entries = [(["政策"], "効果"), (["政策"], "効果")]
        scores = compute_learned_scores(["効果", "高価"], ["政策"], entries)
        assert scores["効果"] == 2.0

    def test_unknown_word_in_entry_ignored(self):
        # エントリの候補が candidates にない → スコアに影響しない
        entries = [(["政策"], "硬化")]
        scores = compute_learned_scores(["効果", "高価"], ["政策"], entries)
        assert scores["効果"] == 0.0
        assert scores["高価"] == 0.0

    def test_max_entries_limits_scan(self):
        entries = [(["政策"], "高価")] * 5
        scores = compute_learned_scores(["効果", "高価"], ["政策"], entries, max_entries=2)
        assert scores["高価"] == 2.0  # max_entries=2 で 2 件のみ参照


# ============================================================
# 6. rerank
# ============================================================

class TestRerank:
    def test_higher_score_moves_to_front(self):
        scores = {"効果": 0.0, "高価": 2.0, "降下": 0.0}
        result = rerank(["効果", "高価", "降下"], scores)
        assert result[0] == "高価"

    def test_stable_sort_preserves_order_on_tie(self):
        scores = {"効果": 0.0, "高価": 0.0, "降下": 0.0}
        result = rerank(["効果", "高価", "降下"], scores)
        assert result == ["効果", "高価", "降下"]

    def test_all_same_score_original_order(self):
        scores = {"A": 1.0, "B": 1.0, "C": 1.0}
        assert rerank(["A", "B", "C"], scores) == ["A", "B", "C"]

    def test_missing_score_treated_as_zero(self):
        scores = {"高価": 1.0}  # 他は scores に含まれない
        result = rerank(["効果", "高価", "降下"], scores)
        assert result[0] == "高価"


# ============================================================
# 7. _split_sentences
# ============================================================

class TestSplitSentences:
    def test_kuten(self):
        parts = _split_sentences("文章1。文章2。")
        assert parts == ["文章1。", "文章2。"]

    def test_question(self):
        parts = _split_sentences("本当？そうだ。")
        assert parts == ["本当？", "そうだ。"]

    def test_exclamation(self):
        parts = _split_sentences("すごい！驚いた。")
        assert parts == ["すごい！", "驚いた。"]

    def test_newline(self):
        parts = _split_sentences("行1\n行2\n")
        assert "行1\n" in parts
        assert "行2\n" in parts

    def test_empty_parts_filtered(self):
        parts = _split_sentences("文章。")
        assert all(p.strip() for p in parts)

    def test_single_sentence(self):
        parts = _split_sentences("文章のみ。")
        assert len(parts) == 1


# ============================================================
# 8. export_alist_elisp / _elisp_str
# ============================================================

class TestElispStr:
    def test_plain_string(self):
        assert _elisp_str("効果") == '"効果"'

    def test_double_quote_escaped(self):
        assert _elisp_str('say "hi"') == '"say \\"hi\\""'

    def test_backslash_escaped(self):
        assert _elisp_str("a\\b") == '"a\\\\b"'


class TestExportAlistElisp:
    def test_empty_alist(self):
        elisp, n_exported, n_dropped = export_alist_elisp({})
        assert "()" in elisp
        assert n_exported == 0
        assert n_dropped == 0

    def test_normal_entry_exported(self):
        alist = {"こうか": [(["政策"], "効果")]}
        elisp, n_exported, n_dropped = export_alist_elisp(alist)
        assert "こうか" in elisp
        assert "政策" in elisp
        assert "効果" in elisp
        assert n_exported == 1
        assert n_dropped == 0

    def test_empty_context_dropped(self):
        alist = {"こうか": [([], "効果"), (["政策"], "高価")]}
        elisp, n_exported, n_dropped = export_alist_elisp(alist)
        assert n_exported == 1
        assert n_dropped == 1

    def test_midasi_with_no_valid_entries_omitted(self):
        # 全エントリが空文脈 → midasi ごと出力されない
        alist = {"こうか": [([], "効果")]}
        elisp, n_exported, _ = export_alist_elisp(alist)
        assert "こうか" not in elisp
        assert n_exported == 0

    def test_multiple_entries_per_midasi(self):
        alist = {"こうか": [(["政策"], "効果"), (["映像"], "高価")]}
        elisp, n_exported, _ = export_alist_elisp(alist)
        assert n_exported == 2
        assert elisp.count("こうか") == 1  # midasi は1回だけ出現
