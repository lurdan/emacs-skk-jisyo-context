;;; skk-jisyo-context.el --- Context-aware homonym correction for ddskk -*- lexical-binding: t; coding: utf-8 -*-

;; Copyright (C) 2026 KURASHIKI Satoru

;; Author: KURASHIKI Satoru
;; Keywords: japanese, skk, input-method

;; This file is not part of GNU Emacs.

;; This program is free software: you can redistribute it and/or
;; modify it under the terms of the GNU General Public License as
;; published by the Free Software Foundation, either version 3 of the
;; License, or (at your option) any later version.

;;; Commentary:

;; 個人辞書（move-to-front 学習）が適合しない場合——同音異義語を異なる
;; 文脈で使い分けるケース——において、確定時の文脈を記憶し、次回変換時に
;; 正しい候補を先頭に補正する。
;;
;; 介入条件:
;;   argmax(context_overlap) ≠ candidates[0]  かつ  max_score > 0
;; 上記を満たさない場合は個人辞書順をそのまま使う（誤介入なし）。
;;
;; 設定例:
;;   (require 'skk-jisyo-context)
;;   (skk-jisyo-context-setup)

;;; Code:

(require 'cl-lib)

;;; ============================================================
;;; カスタマイズ変数
;;; ============================================================

(defgroup skk-jisyo-context nil
  "文脈学習による同音異義語補正。"
  :group 'skk)

(defcustom skk-jisyo-context-enable t
  "non-nil のとき skk-jisyo-context を有効にする。"
  :type 'boolean
  :group 'skk-jisyo-context)

(defcustom skk-jisyo-context-max-entries 30
  "見出し語ごとの学習エントリ上限。"
  :type 'integer
  :group 'skk-jisyo-context)

(defcustom skk-jisyo-context-context-size 5
  "文脈窓サイズ（使用する直近の漢字語数）。"
  :type 'integer
  :group 'skk-jisyo-context)

(defcustom skk-jisyo-context-data-file
  (expand-file-name "~/.skk/skk-jisyo-context-record.el")
  "学習データの永続化ファイルパス。"
  :type 'file
  :group 'skk-jisyo-context)

(defcustom skk-jisyo-context-use-prev-sentence t
  "non-nil のとき直前の文の文脈語も参照する。"
  :type 'boolean
  :group 'skk-jisyo-context)

;;; ============================================================
;;; 内部変数
;;; ============================================================

(defvar skk-jisyo-context--alist nil
  "見出し語 → 確定記録リストの連想リスト。
各エントリは (ctx-words . word) の cons セル。新しい順。")

(defvar skk-jisyo-context--current-words nil
  "現在の文で確定した漢字語のリスト（新しい順）。文境界でリセット。")

(defvar skk-jisyo-context--prev-words nil
  "直前の文で確定した漢字語のリスト（新しい順）。文境界で更新。")

;;; ============================================================
;;; コアロジック
;;; ============================================================

(defun skk-jisyo-context--score (candidates ctx entries)
  "CANDIDATES の各語に context-overlap スコアを付与してハッシュテーブルで返す。
スコア = Σ |entry.ctx ∩ ctx|（全エントリ累積）。"
  (let ((scores (make-hash-table :test 'equal)))
    (dolist (c candidates)
      (puthash c 0 scores))
    (dolist (entry entries)
      (let* ((ectx    (car entry))
             (eword   (cdr entry))
             (overlap (cl-count-if (lambda (w) (member w ctx)) ectx)))
        (when (and (> overlap 0) (gethash eword scores))
          (puthash eword (+ (gethash eword scores) overlap) scores))))
    scores))

(defun skk-jisyo-context--rerank (candidates ctx entries)
  "文脈スコアが先頭候補を上回る候補があるときのみリランクして返す。
スコアが 0 またはトップ不変なら CANDIDATES をそのまま返す。
ENTRIES が nil なら nil を返す（介入しない）。"
  (when entries
    (let* ((scores  (skk-jisyo-context--score candidates ctx entries))
           (top-now (car candidates))
           (best    (car (cl-sort (copy-sequence candidates)
                                  #'>
                                  :key (lambda (c) (gethash c scores 0))))))
      (if (and (> (gethash best scores 0) 0)
               (not (equal best top-now)))
          (cons best (cl-remove best candidates :count 1 :test #'equal))
        candidates))))

(defun skk-jisyo-context--record (midasi ctx word)
  "MIDASI の確定を WORD と CTX（文脈語リスト）とともに alist に記録する。"
  (let ((entries (alist-get midasi skk-jisyo-context--alist nil nil #'equal)))
    (push (cons ctx word) entries)
    (when (> (length entries) skk-jisyo-context-max-entries)
      (setq entries (cl-subseq entries 0 skk-jisyo-context-max-entries)))
    (setf (alist-get midasi skk-jisyo-context--alist nil nil #'equal) entries)))

(defun skk-jisyo-context--context-words ()
  "直近 context-size 語を返す（current-words の新しい順、use-prev-sentence が t なら prev-words も含む）。"
  (let* ((all (if skk-jisyo-context-use-prev-sentence
                  (append skk-jisyo-context--current-words
                          skk-jisyo-context--prev-words)
                skk-jisyo-context--current-words))
         (n   (min (length all) skk-jisyo-context-context-size)))
    (cl-subseq all 0 n)))

(defun skk-jisyo-context--has-kanji (word)
  "WORD が漢字（U+4E00-U+9FFF）を含むか判定する。"
  (cl-some (lambda (c) (and (>= c #x4e00) (<= c #x9fff)))
           (string-to-list word)))

;;; ============================================================
;;; 文境界
;;; ============================================================

(defconst skk-jisyo-context--sentence-end-chars
  '(?。 ?？ ?！ ?\n)
  "文境界とみなす文字のリスト。")

(defun skk-jisyo-context--sentence-end-p (char)
  "CHAR が文境界文字なら non-nil を返す。"
  (memq char skk-jisyo-context--sentence-end-chars))

(defun skk-jisyo-context--on-sentence-boundary ()
  "文境界を検出したとき current-words を prev-words に移してリセットする。"
  (setq skk-jisyo-context--prev-words skk-jisyo-context--current-words)
  (setq skk-jisyo-context--current-words nil))

;;; ============================================================
;;; フック処理
;;; ============================================================

(defun skk-jisyo-context--on-kakutei (midasi word)
  "確定イベントを処理する。alist への記録と context-words の更新を行う。"
  (let ((ctx (skk-jisyo-context--context-words)))
    (skk-jisyo-context--record midasi ctx word))
  (when (skk-jisyo-context--has-kanji word)
    (push word skk-jisyo-context--current-words)))

(defun skk-jisyo-context--apply-rerank (midasi candidates)
  "MIDASI と CANDIDATES を受け取り、文脈に基づいてリランクした候補リストを返す。
介入条件を満たさない場合は CANDIDATES をそのまま返す。
非文字列候補（数値変換 cons 等）はリスト末尾に保持する。"
  (let* ((entries  (alist-get midasi skk-jisyo-context--alist nil nil #'equal))
         (ctx      (skk-jisyo-context--context-words))
         (strings  (cl-remove-if-not #'stringp candidates))
         (non-str  (cl-remove-if     #'stringp candidates))
         (reranked (skk-jisyo-context--rerank strings ctx entries)))
    (if (and reranked (not (equal reranked strings)))
        (append reranked non-str)
      candidates)))

;;; ============================================================
;;; ddskk 統合アドバイス
;;; ============================================================

(define-advice skk-kakutei-initialize
    (:before (&optional kakutei-word) skk-jisyo-context)
  "確定時に文脈記録を更新する。skk-study と同一パターン。"
  (when (and kakutei-word
             skk-jisyo-context-enable
             (boundp 'skk-henkan-key)
             skk-henkan-key)
    (skk-jisyo-context--on-kakutei skk-henkan-key kakutei-word)))

(define-advice skk-henkan-1
    (:filter-return (result) skk-jisyo-context)
  "初回変換時（count=0）に skk-henkan-list を文脈でリランクする。"
  (when (and result
             skk-jisyo-context-enable
             (boundp 'skk-henkan-count)
             (zerop skk-henkan-count)
             (boundp 'skk-henkan-key)
             skk-henkan-key
             (boundp 'skk-henkan-list))
    (let* ((midasi skk-henkan-key)
           (new-list (skk-jisyo-context--apply-rerank midasi skk-henkan-list)))
      (unless (equal new-list skk-henkan-list)
        (setq skk-henkan-list new-list)
        (setq result (car skk-henkan-list)))))
  result)

(defun skk-jisyo-context--post-command ()
  "post-command-hook: 文境界文字が入力されたら context をローテートする。"
  (when (and skk-jisyo-context-enable
             (not (minibufferp))
             (boundp 'skk-mode) skk-mode)
    (let ((c (char-before (point))))
      (when (and c (skk-jisyo-context--sentence-end-p c))
        (skk-jisyo-context--on-sentence-boundary)))))

;;; ============================================================
;;; 永続化
;;; ============================================================

(defun skk-jisyo-context-save ()
  "学習データを `skk-jisyo-context-data-file' に保存する。"
  (interactive)
  (let ((dir (file-name-directory skk-jisyo-context-data-file)))
    (when (and dir (not (file-exists-p dir)))
      (make-directory dir t)))
  (with-temp-file skk-jisyo-context-data-file
    (insert ";; skk-jisyo-context data file — do not edit manually  -*- lexical-binding: t -*-\n")
    (insert "(setq skk-jisyo-context--alist\n  '")
    (prin1 skk-jisyo-context--alist (current-buffer))
    (insert ")\n")))

(defun skk-jisyo-context-load ()
  "学習データを `skk-jisyo-context-data-file' から読み込む。"
  (interactive)
  (when (file-readable-p skk-jisyo-context-data-file)
    (load skk-jisyo-context-data-file 'noerror 'nomessage)))

(defun skk-jisyo-context--merge-alist (base new)
  "BASE alist に NEW alist をマージして新しい alist を返す（非破壊的）。
同じ midasi のエントリは BASE が先、NEW が後の順に結合し
`skk-jisyo-context-max-entries' で切る。"
  (let ((result (mapcar (lambda (p) (cons (car p) (copy-sequence (cdr p)))) base)))
    (dolist (pair new result)
      (let* ((midasi      (car pair))
             (new-entries (cdr pair))
             (combined    (append (alist-get midasi result nil nil #'equal)
                                  new-entries)))
        (setf (alist-get midasi result nil nil #'equal)
              (if (> (length combined) skk-jisyo-context-max-entries)
                  (cl-subseq combined 0 skk-jisyo-context-max-entries)
                combined))))))

(defun skk-jisyo-context-merge-file (file)
  "FILE の alist を現在の `skk-jisyo-context--alist' にマージする。
FILE が存在しない場合は何もしない。"
  (interactive "fマージするファイル: ")
  (when (file-readable-p file)
    (let ((original skk-jisyo-context--alist)
          merged)
      (let ((skk-jisyo-context--alist nil))
        (load file 'noerror 'nomessage)
        (setq merged (skk-jisyo-context--merge-alist original skk-jisyo-context--alist)))
      (setq skk-jisyo-context--alist merged))))

;;; ============================================================
;;; セットアップ
;;; ============================================================

(defun skk-jisyo-context-setup ()
  "skk-jisyo-context を有効化する。init.el から呼ぶ。"
  (skk-jisyo-context-load)
  (add-hook 'post-command-hook #'skk-jisyo-context--post-command)
  (add-hook 'kill-emacs-hook   #'skk-jisyo-context-save))

(provide 'skk-jisyo-context)

;; Local Variables:
;; coding: utf-8
;; indent-tabs-mode: nil
;; End:

;;; skk-jisyo-context.el ends here
