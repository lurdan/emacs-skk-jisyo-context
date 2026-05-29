;;; skk-jisyo-context-test.el --- ERT tests for skk-jisyo-context.el -*- coding: utf-8 -*-

;; TDD 順序:
;;   1. スコアリング
;;   2. リランク（保守的介入）
;;   3. 確定記録
;;   4. 文脈語収集・文境界
;;   5. フック統合: 確定記録（skk-kakutei-initialize 相当）
;;   6. フック統合: リランク（skk-henkan-1 :filter-return 相当）
;;   7. 永続化（save / load）
;;   8. マージ

(require 'ert)
(require 'skk-jisyo-context)

;;; ============================================================
;;; 1. スコアリング
;;; ============================================================

(ert-deftest skk-jisyo-context--score/no-entries ()
  "エントリがない場合はすべて 0。"
  (let ((scores (skk-jisyo-context--score '("効果" "高価" "降下")
                                           '("薬")
                                           nil)))
    (should (= 0 (gethash "効果" scores 0)))
    (should (= 0 (gethash "高価" scores 0)))
    (should (= 0 (gethash "降下" scores 0)))))

(ert-deftest skk-jisyo-context--score/overlap-counted ()
  "文脈に一致したエントリのスコアが 1 になる。"
  (let* ((entries (list (cons '("薬" "治療") "効果")
                        (cons '("値段" "品")  "高価")))
         (scores (skk-jisyo-context--score '("効果" "高価" "降下")
                                            '("薬" "副作用")
                                            entries)))
    (should (= 1 (gethash "効果" scores 0)))
    (should (= 0 (gethash "高価" scores 0)))
    (should (= 0 (gethash "降下" scores 0)))))

(ert-deftest skk-jisyo-context--score/accumulates-across-entries ()
  "同じ候補に複数エントリが一致するとスコアが累積する。"
  (let* ((entries (list (cons '("薬") "効果")
                        (cons '("薬") "効果")))
         (scores (skk-jisyo-context--score '("効果" "高価")
                                            '("薬")
                                            entries)))
    (should (= 2 (gethash "効果" scores 0)))))

(ert-deftest skk-jisyo-context--score/candidate-not-in-list-ignored ()
  "candidates に含まれない語はスコアを持たない。"
  (let* ((entries (list (cons '("薬") "硬化")))
         (scores (skk-jisyo-context--score '("効果" "高価")
                                            '("薬")
                                            entries)))
    (should-not (gethash "硬化" scores nil))))

;;; ============================================================
;;; 2. リランク（保守的介入）
;;; ============================================================

(ert-deftest skk-jisyo-context--rerank/no-entries-returns-nil ()
  "エントリがなければ nil を返す（介入しない）。"
  (should-not (skk-jisyo-context--rerank '("効果" "高価" "降下")
                                          '("薬")
                                          nil)))

(ert-deftest skk-jisyo-context--rerank/all-zero-returns-candidates ()
  "スコアがすべて 0 のとき candidates をそのまま返す（介入しない）。"
  (let* ((entries (list (cons '("全然関係ない") "高価")))
         (result (skk-jisyo-context--rerank '("効果" "高価" "降下")
                                             '("薬")
                                             entries)))
    (should (equal result '("効果" "高価" "降下")))))

(ert-deftest skk-jisyo-context--rerank/best-already-top ()
  "スコア最高が既に先頭なら candidates をそのまま返す。"
  (let* ((entries (list (cons '("薬") "効果")))
         (result (skk-jisyo-context--rerank '("効果" "高価" "降下")
                                             '("薬")
                                             entries)))
    (should (equal result '("効果" "高価" "降下")))))

(ert-deftest skk-jisyo-context--rerank/best-moves-to-front ()
  "最高スコア候補が先頭に移動する。"
  (let* ((entries (list (cons '("薬") "高価")))
         (result (skk-jisyo-context--rerank '("効果" "高価" "降下")
                                             '("薬")
                                             entries)))
    (should (string= (car result) "高価"))
    (should (member "効果" result))
    (should (member "降下" result))))

(ert-deftest skk-jisyo-context--rerank/relative-order-preserved ()
  "先頭移動後、残りの相対順が保たれる。"
  (let* ((entries (list (cons '("薬") "降下")))
         (result (skk-jisyo-context--rerank '("効果" "高価" "降下")
                                             '("薬")
                                             entries)))
    (should (equal result '("降下" "効果" "高価")))))

;;; ============================================================
;;; 3. 確定記録
;;; ============================================================

(ert-deftest skk-jisyo-context--record/basic ()
  "エントリが追加される。"
  (let ((skk-jisyo-context--alist nil))
    (skk-jisyo-context--record "こうか" '("薬") "効果")
    (let ((entries (alist-get "こうか" skk-jisyo-context--alist nil nil #'equal)))
      (should (= 1 (length entries)))
      (should (equal (car entries) (cons '("薬") "効果"))))))

(ert-deftest skk-jisyo-context--record/newest-first ()
  "新しいエントリが先頭に来る。"
  (let ((skk-jisyo-context--alist nil))
    (skk-jisyo-context--record "こうか" '("研究") "効果")
    (skk-jisyo-context--record "こうか" '("値段") "高価")
    (let ((entries (alist-get "こうか" skk-jisyo-context--alist nil nil #'equal)))
      (should (equal (caar entries) '("値段"))))))

(ert-deftest skk-jisyo-context--record/capped-at-max-entries ()
  "上限を超えたら古いエントリを捨てる。"
  (let ((skk-jisyo-context--alist nil)
        (skk-jisyo-context-max-entries 3))
    (skk-jisyo-context--record "こうか" '("A") "効果")
    (skk-jisyo-context--record "こうか" '("B") "高価")
    (skk-jisyo-context--record "こうか" '("C") "降下")
    (skk-jisyo-context--record "こうか" '("D") "効果")
    (let ((entries (alist-get "こうか" skk-jisyo-context--alist nil nil #'equal)))
      (should (= 3 (length entries)))
      (should-not (cl-find '("A") entries :key #'car :test #'equal)))))

(ert-deftest skk-jisyo-context--record/multiple-midasi ()
  "異なる見出し語のエントリは独立している。"
  (let ((skk-jisyo-context--alist nil))
    (skk-jisyo-context--record "こうか" '("薬") "効果")
    (skk-jisyo-context--record "てんき" '("明日") "天気")
    (should (= 1 (length (alist-get "こうか" skk-jisyo-context--alist nil nil #'equal))))
    (should (= 1 (length (alist-get "てんき" skk-jisyo-context--alist nil nil #'equal))))))

;;; ============================================================
;;; 4. 文脈語収集・文境界
;;; ============================================================

(ert-deftest skk-jisyo-context--context-words/returns-recent-n ()
  "直近 context-size 語を返す（新しい順）。"
  (let ((skk-jisyo-context--current-words '("政策" "天気" "効果"))
        (skk-jisyo-context--prev-words nil)
        (skk-jisyo-context-context-size 2))
    (should (equal (skk-jisyo-context--context-words) '("政策" "天気")))))

(ert-deftest skk-jisyo-context--context-words/fewer-than-window ()
  "語数がウィンドウより少なければ全部返す。"
  (let ((skk-jisyo-context--current-words '("効果"))
        (skk-jisyo-context--prev-words nil)
        (skk-jisyo-context-context-size 5))
    (should (equal (skk-jisyo-context--context-words) '("効果")))))

(ert-deftest skk-jisyo-context--context-words/includes-prev-words ()
  "use-prev-sentence が t のとき前文の語も含む。"
  (let ((skk-jisyo-context--current-words '("天気"))
        (skk-jisyo-context--prev-words '("政策" "研究"))
        (skk-jisyo-context-context-size 3)
        (skk-jisyo-context-use-prev-sentence t))
    (let ((ctx (skk-jisyo-context--context-words)))
      (should (member "天気" ctx))
      (should (member "政策" ctx)))))

(ert-deftest skk-jisyo-context--context-words/excludes-prev-words-when-disabled ()
  "use-prev-sentence が nil のとき前文の語を含まない。"
  (let ((skk-jisyo-context--current-words '("天気"))
        (skk-jisyo-context--prev-words '("政策" "研究"))
        (skk-jisyo-context-context-size 5)
        (skk-jisyo-context-use-prev-sentence nil))
    (let ((ctx (skk-jisyo-context--context-words)))
      (should (member "天気" ctx))
      (should-not (member "政策" ctx)))))

(ert-deftest skk-jisyo-context--context-words/capped-at-context-size ()
  "context-size で切り捨てられる。"
  (let ((skk-jisyo-context--current-words '("A" "B" "C"))
        (skk-jisyo-context--prev-words '("D" "E" "F"))
        (skk-jisyo-context-context-size 4)
        (skk-jisyo-context-use-prev-sentence t))
    (should (= 4 (length (skk-jisyo-context--context-words))))))

(ert-deftest skk-jisyo-context--sentence-end-p/kuten ()
  "。の後は文境界。"
  (should (skk-jisyo-context--sentence-end-p ?。)))

(ert-deftest skk-jisyo-context--sentence-end-p/question ()
  "？の後は文境界。"
  (should (skk-jisyo-context--sentence-end-p ?？)))

(ert-deftest skk-jisyo-context--sentence-end-p/exclamation ()
  "！の後は文境界。"
  (should (skk-jisyo-context--sentence-end-p ?！)))

(ert-deftest skk-jisyo-context--sentence-end-p/newline ()
  "改行は文境界。"
  (should (skk-jisyo-context--sentence-end-p ?\n)))

(ert-deftest skk-jisyo-context--sentence-end-p/kanji-not-boundary ()
  "漢字は文境界でない。"
  (should-not (skk-jisyo-context--sentence-end-p ?効)))

(ert-deftest skk-jisyo-context--on-sentence-boundary/rotates-words ()
  "文境界で current-words が prev-words に移り、current がリセットされる。"
  (let ((skk-jisyo-context--current-words '("効果" "政策"))
        (skk-jisyo-context--prev-words nil))
    (skk-jisyo-context--on-sentence-boundary)
    (should (equal skk-jisyo-context--prev-words '("効果" "政策")))
    (should (null skk-jisyo-context--current-words))))

(ert-deftest skk-jisyo-context--on-sentence-boundary/empty-is-safe ()
  "current-words が空でも正常に動作する。"
  (let ((skk-jisyo-context--current-words nil)
        (skk-jisyo-context--prev-words '("古い")))
    (skk-jisyo-context--on-sentence-boundary)
    (should (null skk-jisyo-context--prev-words))
    (should (null skk-jisyo-context--current-words))))

;;; ============================================================
;;; 5. フック統合: 確定記録 (skk-kakutei-initialize 相当)
;;; ============================================================

(ert-deftest skk-jisyo-context--on-kakutei/records-to-alist ()
  "確定時に alist へ記録され、current-words にも追加される。"
  (let ((skk-jisyo-context--alist nil)
        (skk-jisyo-context--current-words '("研究"))
        (skk-jisyo-context--prev-words nil))
    (skk-jisyo-context--on-kakutei "こうか" "効果")
    (let ((entries (alist-get "こうか" skk-jisyo-context--alist nil nil #'equal)))
      (should (= 1 (length entries)))
      (should (member "研究" (caar entries))))))

(ert-deftest skk-jisyo-context--on-kakutei/kanji-added-to-context ()
  "確定語（漢字含む）が current-words に追加される。"
  (let ((skk-jisyo-context--alist nil)
        (skk-jisyo-context--current-words nil)
        (skk-jisyo-context--prev-words nil))
    (skk-jisyo-context--on-kakutei "こうか" "効果")
    (should (member "効果" skk-jisyo-context--current-words))))

(ert-deftest skk-jisyo-context--on-kakutei/non-kanji-not-added ()
  "漢字を含まない確定語は current-words に追加されない。"
  (let ((skk-jisyo-context--alist nil)
        (skk-jisyo-context--current-words nil)
        (skk-jisyo-context--prev-words nil))
    (skk-jisyo-context--on-kakutei "する" "する")
    (should (null skk-jisyo-context--current-words))))

;;; ============================================================
;;; 6. フック統合: リランク (skk-henkan-1 :filter-return 相当)
;;; ============================================================

(ert-deftest skk-jisyo-context--apply-rerank/no-entries ()
  "alist にエントリがなければリストを変更しない。"
  (let ((skk-jisyo-context--alist nil)
        (skk-jisyo-context--current-words nil)
        (skk-jisyo-context--prev-words nil))
    (let ((result (skk-jisyo-context--apply-rerank "こうか"
                                                    '("効果" "高価" "降下"))))
      (should (equal result '("効果" "高価" "降下"))))))

(ert-deftest skk-jisyo-context--apply-rerank/context-triggers-reorder ()
  "文脈語がエントリに一致すれば best を先頭に移動する。"
  (let ((skk-jisyo-context--alist nil)
        (skk-jisyo-context--current-words '("政策"))
        (skk-jisyo-context--prev-words nil))
    (skk-jisyo-context--record "こうか" '("政策") "高価")
    (let ((result (skk-jisyo-context--apply-rerank "こうか"
                                                    '("効果" "高価" "降下"))))
      (should (string= (car result) "高価")))))

(ert-deftest skk-jisyo-context--apply-rerank/preserves-non-string-candidates ()
  "リランク時に非文字列候補（数値変換 cons など）が失われない。"
  (let ((skk-jisyo-context--alist nil)
        (skk-jisyo-context--current-words '("政策"))
        (skk-jisyo-context--prev-words nil))
    (skk-jisyo-context--record "こうか" '("政策") "高価")
    (let* ((candidates (list "効果" "高価" "降下" (cons 1 "一")))
           (result (skk-jisyo-context--apply-rerank "こうか" candidates)))
      (should (string= (car result) "高価"))
      (should (member (cons 1 "一") result)))))

;;; ============================================================
;;; 7. 永続化（save / load）
;;; ============================================================

(ert-deftest skk-jisyo-context--save-and-load ()
  "save した alist を load で復元できる。"
  (let ((tmp (make-temp-file "skk-jisyo-context-test"))
        (skk-jisyo-context--alist nil))
    (skk-jisyo-context--record "こうか" '("薬") "効果")
    (skk-jisyo-context--record "てんき" '("明日") "天気")
    (let ((skk-jisyo-context-data-file tmp))
      (skk-jisyo-context-save)
      (setq skk-jisyo-context--alist nil)
      (skk-jisyo-context-load)
      (should (alist-get "こうか" skk-jisyo-context--alist nil nil #'equal))
      (should (alist-get "てんき" skk-jisyo-context--alist nil nil #'equal)))
    (delete-file tmp)))

(ert-deftest skk-jisyo-context--save-and-load/roundtrips-entries ()
  "save/load でエントリの内容も保持される。"
  (let ((tmp (make-temp-file "skk-jisyo-context-test"))
        (skk-jisyo-context--alist nil))
    (skk-jisyo-context--record "こうか" '("薬" "治療") "効果")
    (let ((skk-jisyo-context-data-file tmp))
      (skk-jisyo-context-save)
      (setq skk-jisyo-context--alist nil)
      (skk-jisyo-context-load)
      (let ((entries (alist-get "こうか" skk-jisyo-context--alist nil nil #'equal)))
        (should (= 1 (length entries)))
        (should (equal (caar entries) '("薬" "治療")))
        (should (equal (cdar entries) "効果"))))
    (delete-file tmp)))

;;; ============================================================
;;; 8. マージ
;;; ============================================================

(ert-deftest skk-jisyo-context--merge-alist/empty-base ()
  "base が空なら new の内容がそのまま返る。"
  (let* ((new    '(("こうか" (("薬") . "効果"))))
         (result (skk-jisyo-context--merge-alist nil new)))
    (should (alist-get "こうか" result nil nil #'equal))))

(ert-deftest skk-jisyo-context--merge-alist/empty-new ()
  "new が空なら base の内容がそのまま返る。"
  (let* ((base   '(("こうか" (("薬") . "効果"))))
         (result (skk-jisyo-context--merge-alist base nil)))
    (should (alist-get "こうか" result nil nil #'equal))))

(ert-deftest skk-jisyo-context--merge-alist/new-midasi-added ()
  "new に base にない midasi があれば追加される。"
  (let* ((base   '(("こうか"  (("薬") . "効果"))))
         (new    '(("てんき"  (("明日") . "天気"))))
         (result (skk-jisyo-context--merge-alist base new)))
    (should (alist-get "こうか" result nil nil #'equal))
    (should (alist-get "てんき" result nil nil #'equal))))

(ert-deftest skk-jisyo-context--merge-alist/shared-midasi-concatenated ()
  "共通 midasi のエントリは base が先、new が後に結合される。"
  (let* ((base   '(("こうか" (("政策") . "効果"))))
         (new    '(("こうか" (("映像") . "高価"))))
         (result (skk-jisyo-context--merge-alist base new))
         (entries (alist-get "こうか" result nil nil #'equal)))
    (should (= 2 (length entries)))
    (should (equal (cdar entries)  "効果"))   ; base が先頭
    (should (equal (cdadr entries) "高価"))))  ; new が後

(ert-deftest skk-jisyo-context--merge-alist/truncates-to-max-entries ()
  "結合後のエントリ数が max-entries を超えたら切り捨てる。"
  (let* ((skk-jisyo-context-max-entries 3)
         (base   '(("こうか" (("A") . "効果") (("B") . "高価"))))
         (new    '(("こうか" (("C") . "降下") (("D") . "香花"))))
         (result (skk-jisyo-context--merge-alist base new))
         (entries (alist-get "こうか" result nil nil #'equal)))
    (should (= 3 (length entries)))))

(ert-deftest skk-jisyo-context--merge-alist/non-destructive ()
  "base を破壊しない。"
  (let* ((base   (list (list "こうか" (cons '("薬") "効果"))))
         (orig   (copy-tree base))
         (new    '(("こうか" (("政策") . "高価"))))
         (_      (skk-jisyo-context--merge-alist base new)))
    (should (equal base orig))))

(ert-deftest skk-jisyo-context--merge-file/merges-with-current ()
  "ファイルの alist が現在の alist にマージされる。"
  (let ((tmp (make-temp-file "skk-jisyo-context-merge-test" nil ".el"))
        (skk-jisyo-context--alist nil))
    (skk-jisyo-context--record "こうか" '("薬") "効果")
    ;; マージ対象ファイルを作成
    (with-temp-file tmp
      (insert ";; -*- lexical-binding: t -*-\n")
      (insert "(setq skk-jisyo-context--alist\n  '((\"てんき\" ((\"明日\") . \"天気\"))))\n"))
    (skk-jisyo-context-merge-file tmp)
    (should (alist-get "こうか" skk-jisyo-context--alist nil nil #'equal))
    (should (alist-get "てんき" skk-jisyo-context--alist nil nil #'equal))
    (delete-file tmp)))

(ert-deftest skk-jisyo-context--merge-file/missing-file-is-noop ()
  "存在しないファイルを指定しても alist が変わらない。"
  (let ((skk-jisyo-context--alist nil))
    (skk-jisyo-context--record "こうか" '("薬") "効果")
    (skk-jisyo-context-merge-file "/nonexistent/path/file.el")
    (should (alist-get "こうか" skk-jisyo-context--alist nil nil #'equal))))

(provide 'skk-jisyo-context-test)

;; Local Variables:
;; coding: utf-8
;; indent-tabs-mode: nil
;; End:

;;; skk-jisyo-context-test.el ends here
