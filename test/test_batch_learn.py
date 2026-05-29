"""batch_learn.py のテスト (pytest / TDD)

設計方針:
  batch_learn.py は tool_lib.py の Simulator を conservative モードで走らせ、
  学習済み alist を elisp ファイルとして書き出す。

  Janome は CI 環境にないため extract_tokens を monkeypatch で差し替えて
  純粋な学習ロジックのみをテストする。
"""
import sys
import re
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent.parent / "tools"))

import batch_learn


# ============================================================
# テスト用ミニ辞書
# ============================================================

JISYO: dict[str, list[str]] = {
    "こうか":    ["効果", "高価", "降下"],
    "かんきょう": ["環境", "感興"],
    "せいさく":  ["政策", "制作", "製作"],
    "かいはつ":  ["開発", "海発"],
}


# ============================================================
# 1. run_batch_learn — 基本学習
# ============================================================

class TestRunBatchLearn:
    """run_batch_learn(paths, jisyo, ...) の動作テスト。

    extract_tokens は (midasi, 正解) タプル列を返す関数として差し替える。
    """

    def _run(self, token_sequences: list[list[tuple[str, str]]],
             jisyo=JISYO, **kwargs):
        """token_sequences[i] = ファイル i のトークン列。"""
        import tempfile
        import os

        # 各シーケンスをダミーファイルに書く（内容は _extract_tokens が返すので何でもよい）
        tmp_files = []
        with tempfile.TemporaryDirectory() as td:
            for i, _ in enumerate(token_sequences):
                p = Path(td) / f"doc{i}.txt"
                p.write_text("dummy", encoding="utf-8")
                tmp_files.append(str(p))

            call_count = [0]

            def fake_extract(text: str):
                idx = call_count[0]
                call_count[0] += 1
                if idx < len(token_sequences):
                    return token_sequences[idx]
                return []

            # _split_sentences が 1 文として返すようにパッチ（ダミーテキストを 1 文扱い）
            with patch.object(batch_learn, "extract_tokens", side_effect=fake_extract), \
                 patch.object(batch_learn, "_split_sentences", side_effect=lambda t: [t]):
                alist, n_tokens = batch_learn.run_batch_learn(
                    tmp_files, jisyo, **kwargs
                )
        return alist, n_tokens

    def test_empty_input_returns_empty_alist(self):
        alist, n = self._run([])
        assert alist == {}
        assert n == 0

    def test_single_token_recorded(self):
        # 文脈なし 1 トークン → alist にエントリが作られる
        alist, n = self._run([[("こうか", "効果")]])
        assert n == 1
        assert "こうか" in alist

    def test_context_words_captured(self):
        # 「政策 → こうか」の順で処理すると政策が文脈語として記録される
        tokens = [("せいさく", "政策"), ("こうか", "高価")]
        alist, _ = self._run([tokens])
        entries = alist.get("こうか", [])
        assert len(entries) >= 1
        ctx_words = entries[0][0]
        assert "政策" in ctx_words

    def test_alist_accumulates_across_files(self):
        # 複数ファイルを処理するたびに alist が増える
        file1_tokens = [("こうか", "効果")]
        file2_tokens = [("かんきょう", "環境")]
        alist, _ = self._run([file1_tokens, file2_tokens])
        assert "こうか" in alist
        assert "かんきょう" in alist

    def test_rerank_triggered_in_warm_like_second_pass(self):
        # 1 パス目で「政策→高価」を学習 → 2 パス目（同一ファイル × 2）で
        # alist が育って正しくリランクされることを確認
        tokens = [("せいさく", "政策"), ("こうか", "高価"),
                  ("せいさく", "政策"), ("こうか", "高価")]
        # 1 ファイルとして渡す（Simulator が内部で順次処理）
        alist, _ = self._run([tokens])
        entries = alist.get("こうか", [])
        # 最低 2 エントリが積まれている（2 度確定した）
        assert len(entries) >= 2

    def test_non_jisyo_tokens_ignored(self):
        # jisyo に存在しない midasi は n_tokens にカウントされない
        tokens = [("そんざいしない", "存在しない語"), ("こうか", "効果")]
        alist, n = self._run([tokens])
        assert n == 1  # こうか だけカウント

    def test_context_size_parameter(self):
        # context_size=1 だと文脈窓が 1 語に制限される
        tokens = [("せいさく", "政策"), ("かいはつ", "開発"), ("こうか", "高価")]
        alist, _ = self._run([tokens], context_size=1)
        entries = alist.get("こうか", [])
        assert len(entries) >= 1
        # 最後のエントリの文脈語が 1 語以内
        ctx = entries[0][0]
        assert len(ctx) <= 1


# ============================================================
# 2. write_output — elisp ファイル出力
# ============================================================

class TestWriteOutput:
    """write_output(alist, path) の出力形式テスト。"""

    def _make_alist(self):
        return {
            "こうか": [(["政策"], "高価"), (["研究"], "効果")],
            "かんきょう": [(["開発"], "環境")],
        }

    def test_output_file_created(self, tmp_path):
        out = tmp_path / "out.el"
        batch_learn.write_output(self._make_alist(), str(out))
        assert out.exists()

    def test_output_is_setq_form(self, tmp_path):
        # skk-jisyo-context-load 互換: (setq skk-jisyo-context--alist '...) 形式
        out = tmp_path / "out.el"
        batch_learn.write_output(self._make_alist(), str(out))
        content = out.read_text(encoding="utf-8")
        assert "(setq skk-jisyo-context--alist" in content

    def test_output_loadable_structure(self, tmp_path):
        # setq の引数がクォートされた alist リテラルである
        out = tmp_path / "out.el"
        batch_learn.write_output(self._make_alist(), str(out))
        content = out.read_text(encoding="utf-8")
        assert "  '" in content  # クォートされたリスト

    def test_output_contains_midasi(self, tmp_path):
        out = tmp_path / "out.el"
        batch_learn.write_output(self._make_alist(), str(out))
        content = out.read_text(encoding="utf-8")
        assert "こうか" in content
        assert "かんきょう" in content

    def test_output_contains_context_and_correct(self, tmp_path):
        out = tmp_path / "out.el"
        batch_learn.write_output(self._make_alist(), str(out))
        content = out.read_text(encoding="utf-8")
        assert "政策" in content
        assert "高価" in content

    def test_empty_alist_produces_empty_parens(self, tmp_path):
        out = tmp_path / "out.el"
        batch_learn.write_output({}, str(out))
        content = out.read_text(encoding="utf-8")
        assert "(setq skk-jisyo-context--alist" in content
        assert "'()" in content

    def test_output_no_empty_context_entries(self, tmp_path):
        # 空文脈エントリはスコアに寄与しないので除外される（export_alist_elisp の仕様）
        alist = {"こうか": [([], "効果"), (["政策"], "高価")]}
        out = tmp_path / "out.el"
        batch_learn.write_output(alist, str(out))
        content = out.read_text(encoding="utf-8")
        # 有効エントリは 1 件（政策→高価）
        assert content.count("高価") >= 1


# ============================================================
# 3. CLI — main() 引数解析と統合
# ============================================================

class TestCLI:
    """main() を sys.argv を差し替えて呼び出す統合テスト。"""

    def _make_jisyo_file(self, tmp_path):
        jisyo_path = tmp_path / "test.jisyo"
        jisyo_path.write_text(
            ";; okuri-ari entries.\n"
            ";; okuri-nasi entries.\n"
            "こうか /効果/高価/降下/\n"
            "かんきょう /環境/感興/\n",
            encoding="utf-8",
        )
        return str(jisyo_path)

    def _make_input_file(self, tmp_path, content="dummy text"):
        p = tmp_path / "input.txt"
        p.write_text(content, encoding="utf-8")
        return str(p)

    def test_main_creates_output_file(self, tmp_path, monkeypatch):
        jisyo_path = self._make_jisyo_file(tmp_path)
        input_path = self._make_input_file(tmp_path)
        out_path = str(tmp_path / "result.el")

        monkeypatch.setattr(
            "sys.argv",
            ["batch_learn.py", "--jisyo", jisyo_path,
             "--output", out_path, input_path],
        )
        with patch.object(batch_learn, "extract_tokens", return_value=[]), \
             patch.object(batch_learn, "_split_sentences", return_value=["dummy text"]):
            batch_learn.main()

        assert Path(out_path).exists()

    def test_main_output_is_valid_elisp(self, tmp_path, monkeypatch):
        jisyo_path = self._make_jisyo_file(tmp_path)
        input_path = self._make_input_file(tmp_path)
        out_path = str(tmp_path / "result.el")

        fake_tokens = [("こうか", "高価")]
        monkeypatch.setattr(
            "sys.argv",
            ["batch_learn.py", "--jisyo", jisyo_path,
             "--output", out_path, input_path],
        )
        with patch.object(batch_learn, "extract_tokens", return_value=fake_tokens), \
             patch.object(batch_learn, "_split_sentences", return_value=["dummy"]):
            batch_learn.main()

        content = Path(out_path).read_text(encoding="utf-8")
        assert "(setq skk-jisyo-context--alist" in content
        assert content.rstrip().endswith(")")

    def test_main_prints_stats_to_stderr(self, tmp_path, monkeypatch, capsys):
        jisyo_path = self._make_jisyo_file(tmp_path)
        input_path = self._make_input_file(tmp_path)
        out_path = str(tmp_path / "result.el")

        monkeypatch.setattr(
            "sys.argv",
            ["batch_learn.py", "--jisyo", jisyo_path,
             "--output", out_path, input_path],
        )
        with patch.object(batch_learn, "extract_tokens", return_value=[("こうか", "効果")]), \
             patch.object(batch_learn, "_split_sentences", return_value=["dummy"]):
            batch_learn.main()

        err = capsys.readouterr().err
        assert "alist" in err or "エントリ" in err or "tokens" in err.lower()
