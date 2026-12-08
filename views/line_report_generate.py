# views/line_report_generate.py

import streamlit as st
import datetime
import re
import pandas as pd
from utils.g_sheets import (
    get_all_logs,
    load_quiz_records, 
    load_school_homework_data,
    get_sent_list,      
    update_sent_flag,
    get_quiz_master_dict,
    get_all_accounts,
    load_system_settings
)
from utils.g_drive import get_or_create_student_folder
from utils.api_guard import robust_api_call

TIME_SLOTS = [
    "Aコマ目 (9:30~11:00)", "Bコマ目 (11:10~12:40)",
    "0コマ目 (13:10~14:40)", "1コマ目 (14:50~16:20)",
    "2コマ目 (16:40~18:10)", "3コマ目 (18:20~19:50)", "4コマ目 (20:00~21:30)"
]

# --- キャッシュ関数群 ---
def cached_get_all_logs():
    df = robust_api_call(get_all_logs, fallback_value=pd.DataFrame())
    return df.copy() if not df.empty else df

def cached_load_quiz_records():
    df = robust_api_call(load_quiz_records, fallback_value=pd.DataFrame())
    return df.copy() if not df.empty else df

def cached_load_hw_records():
    df = robust_api_call(load_school_homework_data, fallback_value=pd.DataFrame())
    return df.copy() if not df.empty else df

def cached_get_quiz_master():
    return robust_api_call(get_quiz_master_dict, fallback_value={})

def _split_continuous_skip_logs(df):
    """通常レポート行と、連続コマ自動生成行（報告書省略）を分離する"""
    if df.empty:
        return df, df
    mask = pd.Series(False, index=df.index)
    for col in ['出欠', '出欠状況']:
        if col in df.columns:
            mask |= df[col].astype(str).str.contains('報告書省略', na=False)
    for col in ['授業アドバイス', 'アドバイス', '授業でのアドバイス']:
        if col in df.columns:
            mask |= df[col].astype(str).str.contains('報告書統合済み|報告書に統合', na=False)
    return df[~mask], df[mask]

def _format_combined_period(period1, period2):
    """2つの授業コマ表記を「1コマ目・2コマ目 (14:50~18:10)」形式に結合する"""
    p1_str = str(period1).strip()
    p2_str = str(period2).strip()
    p1_short = p1_str.split(" ")[0]
    p2_short = p2_str.split(" ")[0]

    m1 = re.search(r'\(([^~〜\-]+)[~〜\-]([^)]+)\)', p1_str)
    m2 = re.search(r'\(([^~〜\-]+)[~〜\-]([^)]+)\)', p2_str)
    if m1 and m2:
        return f"{p1_short}・{p2_short} ({m1.group(1).strip()}~{m2.group(2).strip()})"
    return f"{p1_short}・{p2_short}"

def _resolve_display_period(row, student_cont_logs):
    """メイン行に対応する連続2コマ目があれば、まとめて表示するコマ文字列を返す"""
    period = str(row.get("授業コマ", "（未入力）")).strip()
    if student_cont_logs.empty or not period or period == "（未入力）":
        return period

    teacher = str(row.get("担当講師", "")).strip()
    origin_short = period.split(" ")[0]
    expected_next = None
    if period in TIME_SLOTS:
        idx = TIME_SLOTS.index(period)
        if idx + 1 < len(TIME_SLOTS):
            expected_next = TIME_SLOTS[idx + 1]

    for _, c_row in student_cont_logs.iterrows():
        c_period = str(c_row.get("授業コマ", "")).strip()
        if not c_period or c_period == period:
            continue
        c_teacher = str(c_row.get("担当講師", "")).strip()
        c_advice = str(c_row.get("授業アドバイス", c_row.get("アドバイス", c_row.get("授業でのアドバイス", "")))).strip()

        same_teacher = (not teacher or not c_teacher or teacher == c_teacher)
        matched_by_note = (f"{origin_short}からの連続コマ" in c_advice)
        matched_by_slot = (expected_next is not None and c_period == expected_next)

        if same_teacher and (matched_by_note or matched_by_slot):
            return _format_combined_period(period, c_period)

    return period

# --- メイン描画関数 ---
def render_report_generation_tab(can_use_report):
    st.write("授業日を選択するだけで、**校舎ごと**に全生徒のレポートを自動生成します✨")
    
    selected_date = st.date_input("📅 授業日を選択", datetime.date.today(), key="report_target_date")
    date_str = selected_date.strftime("%Y/%m/%d")

    st.divider()

    with st.spinner(f"{date_str} の全データを解析中..."):
        df_all_logs = cached_get_all_logs()
        df_all_quizzes = cached_load_quiz_records()
        df_hw = cached_load_hw_records() 
        quiz_master = cached_get_quiz_master()
        
        settings = robust_api_call(load_system_settings, fallback_value={})
        sys_branch = settings.get("メイン校舎名", "")
        manager_name_from_settings = settings.get("教室長名", "")
        
        if manager_name_from_settings and manager_name_from_settings != "教室長":
            admin_name = manager_name_from_settings
        else:
            accounts_data = robust_api_call(get_all_accounts, fallback_value={})
            admin_name = "教室長"
            
            for account_id, info in accounts_data.items():
                if str(info.get('権限', '')).lower() == 'admin':
                    raw_name = str(info.get('講師名', info.get('名前', '教室長'))).strip()
                    if ' ' in raw_name or '\u3000' in raw_name:
                        split_name = raw_name.replace('\u3000', ' ').split(' ')
                        admin_name = split_name[0]
                    else:
                        admin_name = raw_name
                    break

        if df_all_logs.empty or "APIエラー発生" in df_all_logs.columns:
            st.error("授業記録データの取得に失敗しました。")
            st.stop()

        df_all_logs['日時'] = pd.to_datetime(df_all_logs['日時'], format='mixed', errors='coerce')
        target_date = pd.to_datetime(selected_date).date()
        daily_logs_raw = df_all_logs[df_all_logs['日時'].dt.date == target_date]
        # 🌟 通常行と連続コマ自動生成行に分離（連続行はコマ表記の結合にのみ使用）
        daily_logs, cont_logs = _split_continuous_skip_logs(daily_logs_raw)

        if not df_all_quizzes.empty and "APIエラー発生" not in df_all_quizzes.columns and '日時' in df_all_quizzes.columns:
            df_all_quizzes['日時'] = pd.to_datetime(df_all_quizzes['日時'], format='mixed', errors='coerce')
            daily_quizzes = df_all_quizzes[df_all_quizzes['日時'].dt.date == target_date]
        else:
            daily_quizzes = pd.DataFrame()

    if daily_logs.empty:
        st.info(f"📅 {date_str} の授業記録はまだありません。")
        return

    sent_id_list = robust_api_call(get_sent_list, date_str, fallback_value=[])
    id_col = '生徒ID' if '生徒ID' in daily_logs.columns else None
    name_col = '名前' if '名前' in daily_logs.columns else '生徒名'

    target_students = daily_logs[[id_col, name_col]].drop_duplicates().to_dict('records')

    if can_use_report:
        missing_url_students = []
        for s in target_students:
            s_name = s.get(name_col, "不明")
            s_id = s.get(id_col, "未設定")
            
            student_classes_today = daily_logs[daily_logs[id_col].astype(str) == str(s_id)]
            used_myetore = any("Myeトレ" in str(row.get("テキスト", "")) for _, row in student_classes_today.iterrows())
            
            has_quiz = False
            if not daily_quizzes.empty and '名前' in daily_quizzes.columns:
                student_quizzes = daily_quizzes[daily_quizzes['名前'] == s_name]
                if not student_quizzes.empty:
                    has_quiz = True
                    
            if not has_quiz and not used_myetore:
                missing_url_students.append(s_name)
                
        if missing_url_students:
            st.error(f"🚨 **【答案確認URL 未添付アラート】** 以下の生徒は小テスト記録がないため、報告書に「答案確認URL」が表示されていません。\n\n**{', '.join(missing_url_students)}**")

    branch_dict = {}
    if sys_branch:
        for b in str(sys_branch).split(','):
            b = b.strip()
            if ':' in b:
                b_name, pref = b.split(':', 1)
                branch_dict[pref.strip().lower()] = b_name.strip()
                
    data_buckets = {b_name: [] for b_name in branch_dict.values()}
    data_buckets["体験授業"] = []
    data_buckets["その他"] = []
    
    for s in target_students:
        s_id = str(s.get(id_col, "")).lower()
        if s_id == "trial": 
            data_buckets["体験授業"].append(s)
        else:
            matched = False
            for pref, b_name in branch_dict.items():
                if s_id.startswith(pref):
                    data_buckets[b_name].append(s)
                    matched = True
                    break
            if not matched:
                data_buckets["その他"].append(s)

    display_buckets = {k: v for k, v in data_buckets.items() if len(v) > 0 or k != "その他"}
    
    if not display_buckets:
        st.info("対象の生徒はいません。")
        return
        
    tabs = st.tabs([f"🏫 {k} ({len(v)}名)" for k, v in display_buckets.items()])

    for t_idx, (bucket_name, students) in enumerate(display_buckets.items()):
        with tabs[t_idx]:
            if not students:
                st.caption("対象の生徒はいません。")
                continue

            for s_idx, student_info in enumerate(students):
                student_id = student_info.get(id_col, "未設定")
                student_name = student_info.get(name_col, "不明")

                student_classes = daily_logs[daily_logs[id_col].astype(str) == str(student_id)]
                student_cont_logs = cont_logs[cont_logs[id_col].astype(str) == str(student_id)] if not cont_logs.empty else pd.DataFrame()
                class_sections = []; advice_sections = []; hw_sections = []; parent_msg_sections = []; bring_sections = []
                
                is_myetore_used = False 

                for _, row in student_classes.iterrows():
                    teacher = row.get("担当講師", "（未入力）")
                    subject = row.get("科目", "（未入力）")
                    # 🌟 連続コマがある場合は自動で「1コマ目・2コマ目 (14:50~18:10)」表記に変換
                    period = _resolve_display_period(row, student_cont_logs)
                    
                    text_name = str(row.get("テキスト", "")).strip()
                    if text_name == "nan": text_name = ""
                    end_page = str(row.get("終了ページ", "")).strip()
                    if end_page == "nan": end_page = ""
                    
                    if "Myeトレ" in text_name: 
                        is_myetore_used = True
                    
                    if end_page:
                        progress = "\n " + end_page.replace("\n", "\n ") if "\n" in end_page else end_page
                    elif text_name:
                        progress = f"{text_name}"
                    else:
                        progress = "（未入力）"
                    
                    concentration = row.get("集中力", "")
                    reaction = row.get("ミスへの反応", "")
                    attitude = f"集中力: {concentration} / ミスへの反応: {reaction}" if concentration or reaction else "（未入力）"

                    hw_reason = str(row.get("未達成の理由", "")).strip()
                    hw_fix = str(row.get("本日の修正策", "")).strip()
                    hw_status_line = f"\n・宿題状況：未達成（理由: {hw_reason.replace('その他: ','')} ➡ 対策: {hw_fix.replace('その他: ','')}）" if (hw_reason and hw_reason != "nan") or (hw_fix and hw_fix != "nan") else ""
                    
                    advice = str(row.get("授業アドバイス", row.get("アドバイス", ""))).strip()
                    parent_msg = str(row.get("保護者への連絡", "")).strip()
                    
                    bring = str(row.get("次回の持ち物", "")).strip()
                    if bring and bring != "nan": bring_sections.append(f"・{bring}（{subject}）")
                    
                    next_hw_pages = str(row.get("次回の宿題ページ数", "")).strip()
                    if next_hw_pages == "nan" or next_hw_pages == "-": next_hw_pages = ""

                    hw_content = ""
                    if next_hw_pages: hw_content = f"{next_hw_pages}"

                    prefix = "🎨 【体験内容】" if bucket_name == "体験授業" else "📅 【授業内容】"
                    class_text = f"{prefix}（{period} / {subject} / 担当：{teacher}）\n・進捗：{progress}\n・様子：{attitude}{hw_status_line}"
                    class_sections.append(class_text)

                    if advice and advice != "nan" and advice != "": 
                        advice_sections.append(f"《{subject if bucket_name != '体験授業' else ''} {teacher}先生より》\n{advice}")
                    if parent_msg and parent_msg != "nan" and parent_msg != "": 
                        parent_msg_sections.append(f"《{subject if bucket_name != '体験授業' else ''} {teacher}先生より》\n{parent_msg}")
                    if hw_content: 
                        hw_sections.append(f"《{subject if bucket_name != '体験授業' else ''} {teacher}先生より》\n{hw_content}")

                classes_text = "\n\n".join(class_sections)
                bring_text = f"🎒 【次回の持ち物】\n" + "\n".join(bring_sections) + "\n\n" if bring_sections else ""
                hw_text = f"📘 【次回の宿題】\n" + "\n\n".join(hw_sections) + "\n\n" if hw_sections else ""

                quiz_text = "小テストは実施していません"
                drive_url_line = ""
                quiz_results_list = []
                
                if not daily_quizzes.empty and '名前' in daily_quizzes.columns:
                    student_quizzes = daily_quizzes[daily_quizzes['名前'] == student_name]
                    if not student_quizzes.empty:
                        quiz_results_list = []
                        for _, row in student_quizzes.iterrows():
                            t_name_raw = row.get('テキスト', '不明')
                            chap_raw = row.get('単元', '不明')
                            score = row.get('点数', '不明')
                            
                            t_name = str(t_name_raw).strip()
                            
                            try:
                                chap = str(int(float(chap_raw)))
                            except Exception:
                                chap = str(chap_raw).strip()
                                if chap.endswith('.0'):
                                    chap = chap[:-2]
                            
                            full_marks = 100 
                            
                            for key_in_dict, data_in_dict in quiz_master.items():
                                if t_name in key_in_dict:
                                    full_marks = data_in_dict.get("full_marks", 100)
                                    break 
                            
                            if isinstance(full_marks, float) and full_marks.is_integer():
                                full_marks = int(full_marks)
                                
                            quiz_results_list.append(f"【{t_name} {chap}】: {score}/{full_marks}点")
                        folder_id = robust_api_call(get_or_create_student_folder, student_id, student_name, fallback_value=None)
                        if folder_id:
                            drive_url_line = f"📂 【本日の答案確認URL】\nhttps://drive.google.com/drive/folders/{folder_id}\n\n"

                if is_myetore_used:
                    quiz_results_list.append("Myeトレの該当範囲をご確認ください")
                    
                if quiz_results_list:
                    quiz_text = "\n・".join(quiz_results_list)

                if bucket_name == "体験授業":
                    advices_block = f"🗣️ 【本日の輝いていた点】\n" + "\n\n".join(advice_sections) + "\n\n" if advice_sections else ""
                    msgs_block = f"📢 【今後の課題・ご提案】\n" + "\n\n".join(parent_msg_sections) + "\n\n" if parent_msg_sections else ""
                    line_message = f"保護者様\n\n本日は {student_name} さんの「体験授業」にお越しいただき、ありがとうございました！\n\n{classes_text}\n\n💯 【小テスト結果】\n・{quiz_text}\n\n{drive_url_line}{bring_text}{advices_block}{msgs_block}引き続きよろしくお願いいたします。\n{admin_name}"
                else:
                    advices_block = f"🗣️ 【アドバイス(褒めた点など)】\n" + "\n\n".join(advice_sections) + "\n\n" if advice_sections else ""
                    msgs_block = f"📢 【ご連絡事項】\n" + "\n\n".join(parent_msg_sections) + "\n\n" if parent_msg_sections else ""
                    line_message = f"保護者様\n\nお世話になっております。本日の {student_name} さんの授業報告です。\n\n{classes_text}\n\n💯 【小テスト結果】\n・{quiz_text}\n\n{drive_url_line}{bring_text}{hw_text}{advices_block}{msgs_block}よろしくお願いいたします。\n{admin_name}"

                checkbox_key = f"sent_{date_str}_{student_id}"
                is_already_sent = str(student_id) in sent_id_list
                
                c_check, c_exp = st.columns([1, 9])
                check_val = c_check.checkbox("送済", value=is_already_sent, key=checkbox_key)
                if check_val != is_already_sent:
                    robust_api_call(update_sent_flag, date_str, student_id, check_val)
                    st.rerun()

                label_suffix = " ［✅ 送信完了］" if check_val else ""
                with c_exp:
                    with st.expander(f"👤 {student_name} {label_suffix}", expanded=False):
                        st.code(line_message, language="text")
                        st.caption("👆 コピーしてLINEへペースト！")