# utils/report_guard.py
"""
授業報告書の品質ガード・枠結合処理・保護者向け表現変換モジュール（フェーズ1・案B確定版）
- 案B（5枠分割：学習アドバイス3枠＋保護者連絡2枠＋非公開引継ぎ1枠）
- 5つの各入力欄ごとにNG表現・誤字・タメ口・抜け漏れを分離して返す（各枠のすぐ上に警告表示可能）
- 必須ブロックなし（すべて警告＋確認チェックで保存可／全枠空欄なら警告なし）
- 既存の授業記録スプレッドシート（24列 A〜X）および LINE/メール生成画面と完全互換
"""

import difflib
import re
import pandas as pd

# ==========================================================
# 1. LINE・メール共通の出力見出し定数
# ==========================================================
REPORT_HEADING_ADVICE = "🗣️ 【学習アドバイス】"
REPORT_HEADING_PARENT = "📢 【本日の様子・ご連絡事項】"
REPORT_HEADING_TRIAL_ADVICE = "🗣️ 【本日の輝いていた点】"
REPORT_HEADING_TRIAL_PARENT = "📢 【今後の課題・ご提案】"

# ==========================================================
# 2. 案B（5枠分割）のラベル定数 ＆ 言い換え辞典
# ==========================================================
ADVICE_HEADER_TOPIC = "【本日扱った内容と課題】"
ADVICE_HEADER_TIP = "【具体的な解き方・覚え方のコツ】"
ADVICE_HEADER_HW = "【宿題・今後の演習で意識すること】"

PARENT_HEADER_DONE = "【本日の内容とできたこと・様子】"
PARENT_HEADER_PLAN = "【課題と今後の進め方（塾での方針）】"

# 入力画面に表示する言い換え辞典（折りたたみ用）
REPHRASE_GUIDE_MARKDOWN = """
- ❌ **集中力がない／サボり** → ⭕ 後半やや疲れが見られたため、区切りを入れて切り替えました
- ❌ **もったいない／ケアレスミスばかり** → ⭕ 解法は理解できており、見直し手順の定着で大きく伸びる段階です
- ❌ **家で頑張ってください（丸投げ）** → ⭕ 次回授業の冒頭で基礎演習を組み込み、塾でも徹底フォローします
- ❌ **〜しよう／〜だね！／〜だ。（タメ口）** → ⭕ 〜しましょう／〜でした。（**です・ます調で統一**）
- 💡 **本音・実務指示（ページ数・小テスト番号等）** → 非公開の **「🔒 次回への引継ぎ事項」** へ書いてください
""".strip()

# ==========================================================
# 3. 出力側（LINE・メール共通）プルダウン4項目の自動言い換え
#    ※スプレッドシートの集計値は変更せず、送信文面だけ柔らかく変換
# ==========================================================
CONCENTRATION_PARENT_MAP = {
    "集中できない": "集中を保つのがやや難しい場面あり",
    "ムラあり": "集中に波が見られた",
}

REACTION_PARENT_MAP = {
    "放置しようとした": "解き直しに少し腰が重かった（声かけで実施）",
    "すぐに答えを見たがった": "ヒントや解答を早めに確認したがる傾向あり",
}

HW_REASON_PARENT_MAP = {
    "時間管理(サボり・多忙)": "ご家庭での学習時間の確保が難しかった",
}

HW_FIX_PARENT_MAP = {
    "再約束(マインドセット)": "取り組みタイミングを一緒に再確認",
}


def format_concentration_for_parent(raw_val: str) -> str:
    val = str(raw_val or "").strip()
    if val.lower() == "nan":
        return ""
    return CONCENTRATION_PARENT_MAP.get(val, val)


def format_reaction_for_parent(raw_val: str) -> str:
    val = str(raw_val or "").strip()
    if val.lower() == "nan":
        return ""
    return REACTION_PARENT_MAP.get(val, val)


def format_hw_reason_for_parent(raw_val: str) -> str:
    val = str(raw_val or "").strip()
    if val.lower() == "nan":
        return ""
    converted = HW_REASON_PARENT_MAP.get(val, val)
    return converted.replace("その他: ", "").replace("その他:", "").strip()


def format_hw_fix_for_parent(raw_val: str) -> str:
    val = str(raw_val or "").strip()
    if val.lower() == "nan":
        return ""
    converted = HW_FIX_PARENT_MAP.get(val, val)
    return converted.replace("その他: ", "").replace("その他:", "").strip()


# ==========================================================
# 4. 生徒マスタの「保護者配慮メモ」安全取得ヘルパー
# ==========================================================
CARE_NOTE_COL_CANDIDATES = (
    "保護者配慮メモ",
    "配慮メモ",
    "保護者メモ",
    "保護者注意点",
    "保護者対応メモ",
)


def get_parent_care_note(student_df: pd.DataFrame, student_id: str = "", student_name: str = "") -> str:
    """
    生徒マスタから保護者配慮メモを取得する。
    列がまだ追加されていなくてもエラーにならず空文字を返す安全設計。
    """
    if student_df is None or student_df.empty:
        return ""

    target_col = None
    for col in CARE_NOTE_COL_CANDIDATES:
        if col in student_df.columns:
            target_col = col
            break
    if not target_col:
        return ""

    matched = pd.DataFrame()
    sid_str = str(student_id or "").strip()
    if sid_str and sid_str not in ("NEW", "TRIAL") and "生徒ID" in student_df.columns:
        matched = student_df[student_df["生徒ID"].astype(str).str.strip() == sid_str]

    if matched.empty and student_name:
        name_col = "生徒名" if "生徒名" in student_df.columns else ("名前" if "名前" in student_df.columns else None)
        if name_col:
            norm_target = re.sub(r"[\s\u3000]+", "", str(student_name).strip())
            matched = student_df[
                student_df[name_col].astype(str).apply(lambda x: re.sub(r"[\s\u3000]+", "", x.strip())) == norm_target
            ]

    if matched.empty:
        return ""

    raw = matched.iloc[0].get(target_col, "")
    if pd.isna(raw):
        return ""
    val = str(raw).strip()
    if val.lower() in ("", "nan", "none", "-"):
        return ""
    return val


# ==========================================================
# 5. 分割枠の結合ヘルパー（既存K列・L列へ自然な段落で保存）
# ==========================================================
def combine_split_sections(parts: list[str]) -> str:
    """空でない枠だけを改行結合する（すべて空欄なら "" を返す）"""
    cleaned = [str(p or "").strip() for p in parts if str(p or "").strip()]
    return "\n".join(cleaned)


# ==========================================================
# 6. 品質チェック辞書（実ログ分析ベース・誤検知回避パターン付き）
# ==========================================================
NG_PATTERN_RULES = [
    (r"サボ", "サボり", "「学習ペースが乱れていた」「切り替えに時間がかかった」など客観表現へ"),
    (r"やる気がない|やる気が見えない", "やる気がない", "「やや疲れが見られた」「取り組み始めに時間がかかった」へ"),
    (r"ダメ", "ダメ", "「まだ定着途中」「伸びしろがある」へ"),
    (r"無理(?!をせず|せず|なく|のない)", "無理", "「現時点では難度が高かった」「基礎から段階を踏む必要がある」へ"),
    (r"全然できない|全くできない|まったくできない", "全然できない", "「基礎パターンの反復が必要な段階」へ"),
    (r"勿体無|もったいな", "もったいない", "「ここを押さえれば一気に得点アップできる（伸びしろ）」へ"),
    (r"叩き込|たたき込", "叩き込む", "「基礎から丁寧に反復指導した」へ"),
    (r"放置(?!せず|しない|してきても)", "放置", "「解き直しまで手が回っていなかった」へ"),
    (r"逃げず|逃げ始め|逃げている", "逃げる", "「難しい問題に戸惑う場面もあったが一緒に取り組んだ」へ"),
    (r"最悪|ひどい", "強い否定語", "感情的な評価は避け、具体的な事実や点数のみで表現してください"),
    (r"ヤバ|やば", "ヤバい", "「早めの対策が必要」「重点的に復習したい」へ"),
    (r"(?:（|\()?\s*笑\s*(?:）|\))?(?![顔いっう])", "笑（ネット表現）", "保護者向け報告書では削除してください"),
]

COMMON_TYPO_RULES = [
    (r"大門", "大門 → 「大問」の変換ミスの可能性があります"),
    (r"感じ(?:の)?テスト|感じテスト", "感じテスト → 「漢字テスト」の変換ミスの可能性があります"),
    (r"万店", "万店 → 「満点」の変換ミスの可能性があります"),
    (r"けさんミス", "けさんミス → 「計算ミス」の誤字の可能性があります"),
    (r"ぢゅご", "ぢゅご → 「主語」の誤字の可能性があります"),
    (r"普段どうり", "普段どうり → 「普段通り」の誤字の可能性があります"),
    (r"きそりょく", "きそりょく → 「基礎力」へ漢字変換してください"),
    (r"一門一門", "一門一門 → 「一問一問」の変換ミスの可能性があります"),
    (r"求めれる", "求めれる → 「求められる」が自然です"),
    (r"答えれる", "答えれる → 「答えられる」が自然です"),
    (r"問題文いついて", "問題文いついて → 「問題文について」の誤字の可能性があります"),
    (r"内心(?=(?:点|が|を|と|なら|は))", "内心 → 成績の意味なら「内申」の変換ミスの可能性があります"),
]

SUBJECT_TYPO_RULES = {
    "数学": [
        (r"掃除", "掃除 → 数学では「相似」の変換ミスの可能性があります"),
        (r"錯覚", "錯覚 → 図形では「錯角」の変換ミスの可能性があります"),
        (r"移行(?!し|でき)", "移行 → 方程式では「移項」の変換ミスの可能性があります"),
        (r"面積費", "面積費 → 「面積比」の変換ミスの可能性があります"),
    ],
    "英語": [
        (r"関節疑問文", "関節疑問文 → 「間接疑問文」の変換ミスの可能性があります"),
        (r"疑問視", "疑問視 → 「疑問詞」の変換ミスの可能性があります"),
        (r"分子", "分子 → 英語文法では「分詞」の変換ミスの可能性があります"),
        (r"動詞の原型|原型に", "原型 → 英語文法では「原形」の変換ミスの可能性があります"),
    ],
    "国語": [
        (r"装飾語", "装飾語 → 国語文法では「修飾語」の変換ミスの可能性があります"),
    ],
}

CASUAL_ENDING_PATTERN = re.compile(
    r"(?<!しま)(?:しよう|いこう|行こう|頑張ろう|がんばろう|取り組もう|みよう|見よう|"
    r"気をつけよう|意識しよう|徹底しよう|確認しよう|解こう|直そう|覚えよう|書こう|考えよう|作ろう|復習しよう|目指そう|"
    r"頑張れ|がんばって|頑張って|だった|である|すること|おくこと|注意する|覚えておく|"
    r"たね|だね|るよ|だよ|てね|ってね|してね)"
    r"(?=[。！!？?\n]|$)"
)

LOW_VALUE_ONLY_TEXTS = {
    "特になし", "特になし。", "なし", "なし。", "頑張りました", "頑張りました。",
    "よく頑張りました", "よく頑張りました。", "よくできました", "よくできました。",
    "問題なし", "問題なし。", "特に問題なし", "特に問題なし。",
}


def _normalize_compare_text(text: str) -> str:
    return re.sub(r"[\s\u3000、。,.・!！?？\n]+", "", str(text or ""))


def _is_similar(text_a: str, text_b: str, threshold: float = 0.85, min_len: int = 20) -> bool:
    norm_a = _normalize_compare_text(text_a)
    norm_b = _normalize_compare_text(text_b)
    if len(norm_a) < min_len or len(norm_b) < min_len:
        return False
    return difflib.SequenceMatcher(None, norm_a, norm_b).ratio() >= threshold


def _check_single_box_text(text: str, subject: str = "") -> list[str]:
    """1つの入力欄テキストに対して NG表現・誤字・タメ口をチェックする"""
    warnings = []
    val = str(text or "").strip()
    if not val:
        return warnings

    # 1. NGワード検知（言い換え提案つき）
    for pattern, label, suggestion in NG_PATTERN_RULES:
        if re.search(pattern, val):
            warnings.append(f"🚨 NG表現「{label}」 → {suggestion}")

    # 2. 塾あるある誤字・変換ミス検知
    for pattern, msg in COMMON_TYPO_RULES:
        if re.search(pattern, val):
            warnings.append(f"誤字・表記チェック：{msg}")

    for pattern, msg in SUBJECT_TYPO_RULES.get(str(subject or "").strip(), []):
        if re.search(pattern, val):
            warnings.append(f"誤字・表記チェック（{subject}）：{msg}")

    # 3. タメ口・常体文末検知
    casual_hits = CASUAL_ENDING_PATTERN.findall(val)
    if casual_hits:
        sample = " / ".join(dict.fromkeys([h.strip() for h in casual_hits]))[:40]
        warnings.append(f"口調チェック：タメ口・常体（{sample}）が含まれています。「です・ます調」への統一がおすすめです。")

    return warnings


# ==========================================================
# 7. メイン品質チェック関数（案B：5枠それぞれに警告を分離）
# ==========================================================
def evaluate_split_report_quality(
    adv_topic: str = "",
    adv_tip: str = "",
    adv_hw: str = "",
    p_done: str = "",
    p_plan: str = "",
    subject: str = "",
    is_trial: bool = False,
    trial_advice: str = "",
    trial_parent: str = "",
    has_next_hw: bool = False,
    has_low_quiz: bool = False,
    has_hw_unmet: bool = False,
    last_advice: str = "",
    last_parent_msg: str = "",
    peer_reports: list[dict] | None = None,
    is_group_class: bool = False,
) -> dict:
    """
    案B（5枠分割）および体験授業（2枠）の各入力欄ごとに警告を分離して返す。
    - field_warnings        : 各入力欄のすぐ上に出す警告辞書
    - advice_group_warnings : 学習アドバイス全体に関わる警告（前回コピペ・同コマ重複など）
    - parent_group_warnings : 保護者連絡全体に関わる警告（前回コピペ・同コマ重複など）
    - common_warnings       : 両欄にまたがる警告（アドバイスと保護者連絡の丸コピー）
    - all_warnings          : 全警告リスト（確認チェック表示・保存時ガード用）
    """
    field_warnings = {
        "adv_topic": [],
        "adv_tip": [],
        "adv_hw": [],
        "p_done": [],
        "p_plan": [],
        "trial_advice": [],
        "trial_parent": [],
    }
    advice_group_warnings = []
    parent_group_warnings = []
    common_warnings = []

    if is_trial:
        clean_advice = str(trial_advice or "").strip()
        clean_parent = str(trial_parent or "").strip()

        if not clean_advice and not clean_parent:
            return {
                "advice": "",
                "parent_msg": "",
                "field_warnings": field_warnings,
                "advice_group_warnings": [],
                "parent_group_warnings": [],
                "common_warnings": [],
                "all_warnings": [],
            }

        if clean_advice:
            field_warnings["trial_advice"].extend(_check_single_box_text(clean_advice, subject))
            if clean_advice in LOW_VALUE_ONLY_TEXTS or len(clean_advice) < 15:
                field_warnings["trial_advice"].append("「生徒の長所・褒めた点」が短めです（具体的な様子を一言添えると丁寧です）。")

        if clean_parent:
            field_warnings["trial_parent"].extend(_check_single_box_text(clean_parent, subject))
            if clean_parent in LOW_VALUE_ONLY_TEXTS or len(clean_parent) < 15:
                field_warnings["trial_parent"].append("「保護者へお伝えしたいこと」が短めです。")
    else:
        t_topic = str(adv_topic or "").strip()
        t_tip = str(adv_tip or "").strip()
        t_hw = str(adv_hw or "").strip()
        t_done = str(p_done or "").strip()
        t_plan = str(p_plan or "").strip()

        clean_advice = combine_split_sections([t_topic, t_tip, t_hw])
        clean_parent = combine_split_sections([t_done, t_plan])

        # 5枠ともすべて空欄ならチェックをスキップ（引継ぎのみ記録する運用を邪魔しない）
        if not clean_advice and not clean_parent:
            return {
                "advice": "",
                "parent_msg": "",
                "field_warnings": field_warnings,
                "advice_group_warnings": [],
                "parent_group_warnings": [],
                "common_warnings": [],
                "all_warnings": [],
            }

        # ------------------------------------------------------
        # 1. 学習アドバイス（3枠）の個別チェック
        # ------------------------------------------------------
        if clean_advice:
            # 各枠のNG表現・誤字・タメ口を該当枠の直上へ
            field_warnings["adv_topic"].extend(_check_single_box_text(t_topic, subject))
            field_warnings["adv_tip"].extend(_check_single_box_text(t_tip, subject))
            field_warnings["adv_hw"].extend(_check_single_box_text(t_hw, subject))

            # 各枠の記入漏れ・短文チェック
            if len(t_topic) < 5 or t_topic in LOW_VALUE_ONLY_TEXTS:
                field_warnings["adv_topic"].append(f"{ADVICE_HEADER_TOPIC} が未記入または短めです。")
            if len(t_tip) < 10 or t_tip in LOW_VALUE_ONLY_TEXTS:
                field_warnings["adv_tip"].append(f"{ADVICE_HEADER_TIP} を具体的に書くと保護者満足度が上がります。")
            if has_next_hw and (len(t_hw) < 5 or t_hw in LOW_VALUE_ONLY_TEXTS):
                field_warnings["adv_hw"].append(f"次回の宿題が出ているため、{ADVICE_HEADER_HW} も一言添えるのがおすすめです。")

            # アドバイス全体でのコピペ・重複チェック
            if _is_similar(clean_advice, last_advice, threshold=0.85, min_len=20):
                advice_group_warnings.append("コピペ注意：前回の学習アドバイスとほぼ同一です。本日の具体内容に合わせて微調整してください。")

        # ------------------------------------------------------
        # 2. 本日の様子・ご連絡事項（2枠）の個別チェック
        # ------------------------------------------------------
        if clean_parent:
            # 各枠のNG表現・誤字・タメ口を該当枠の直上へ
            field_warnings["p_done"].extend(_check_single_box_text(t_done, subject))
            field_warnings["p_plan"].extend(_check_single_box_text(t_plan, subject))

            # 各枠の記入漏れ・短文チェック
            if len(t_done) < 10 or t_done in LOW_VALUE_ONLY_TEXTS:
                field_warnings["p_done"].append(f"{PARENT_HEADER_DONE} が未記入または短めです。")

            if (has_low_quiz or has_hw_unmet) and (len(t_plan) < 10 or t_plan in LOW_VALUE_ONLY_TEXTS):
                field_warnings["p_plan"].append(f"小テストの課題または宿題未達成があるため、{PARENT_HEADER_PLAN} に塾でのフォロー方針を添えるのがおすすめです。")
            elif len(t_plan) < 5 or t_plan in LOW_VALUE_ONLY_TEXTS:
                field_warnings["p_plan"].append(f"{PARENT_HEADER_PLAN} が未記入です（順調な回も「次回は応用・次単元へ進みます」と添えると丁寧です）。")

            # 保護者連絡全体でのコピペ・重複チェック
            if _is_similar(clean_parent, last_parent_msg, threshold=0.85, min_len=20):
                parent_group_warnings.append("コピペ注意：前回の保護者連絡とほぼ同一です。本日の様子に合わせて微調整してください。")

    # ----------------------------------------------------------
    # 3. 同コマ別生徒との重複チェック（個別授業のみ）
    # ----------------------------------------------------------
    if not is_group_class and peer_reports:
        if clean_advice:
            for peer in peer_reports:
                if _is_similar(clean_advice, peer.get("advice", ""), threshold=0.90, min_len=25):
                    p_name = peer.get("name", "他の生徒")
                    advice_group_warnings.append(f"同コマ重複注意：学習アドバイスが同じコマの {p_name} さんとほぼ同一です。")
                    break
        if clean_parent:
            for peer in peer_reports:
                if _is_similar(clean_parent, peer.get("parent_msg", ""), threshold=0.90, min_len=25):
                    p_name = peer.get("name", "他の生徒")
                    parent_group_warnings.append(f"同コマ重複注意：保護者連絡が同じコマの {p_name} さんとほぼ同一です。")
                    break

    # ----------------------------------------------------------
    # 4. 両欄にまたがるチェック（アドバイス欄と保護者連絡欄の丸コピー）
    # ----------------------------------------------------------
    if _is_similar(clean_advice, clean_parent, threshold=0.85, min_len=20):
        common_warnings.append("コピペ注意：「学習アドバイス」と「保護者連絡」の内容がほぼ同一です（アドバイス＝解き方のコツ／保護者連絡＝様子と今後の進め方に書き分けると丁寧です）。")

    all_warnings = []
    for k in ("adv_topic", "adv_tip", "adv_hw", "trial_advice"):
        all_warnings.extend(field_warnings[k])
    all_warnings.extend(advice_group_warnings)
    for k in ("p_done", "p_plan", "trial_parent"):
        all_warnings.extend(field_warnings[k])
    all_warnings.extend(parent_group_warnings)
    all_warnings.extend(common_warnings)

    return {
        "advice": clean_advice,
        "parent_msg": clean_parent,
        "field_warnings": field_warnings,
        "advice_group_warnings": advice_group_warnings,
        "parent_group_warnings": parent_group_warnings,
        "common_warnings": common_warnings,
        "all_warnings": all_warnings,
    }