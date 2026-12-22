import streamlit as st
import datetime
import time
import re
import pandas as pd

from utils.g_sheets import (
    get_student_master,
    get_all_teacher_names,
    save_to_spreadsheet,
    save_logs_to_spreadsheet,
    update_student_homework_rate,
    add_new_textbook,        
    get_textbook_master,
    save_quizzes_to_dedicated_sheet,
    get_quiz_master_dict,
    get_type_advice_dict,
    save_draft_to_sheet,
    load_draft_from_sheet,
    delete_draft_from_sheet,
    get_all_logs,
    save_school_work_progress_logs 
)
from utils.calc_logic import (
    calculate_hw_rate, 
    calculate_quiz_points, 
    calculate_motivation_rank
)
from utils.api_guard import robust_api_call
from utils.report_guard import (
    REPHRASE_GUIDE_MARKDOWN,
    REPORT_HEADING_ADVICE,
    REPORT_HEADING_PARENT,
    REPORT_HEADING_TRIAL_ADVICE,
    REPORT_HEADING_TRIAL_PARENT,
    get_parent_care_note,
    combine_split_sections,
    evaluate_split_report_quality,
)

# --- 🚀 キャッシュ関数群 ---
def cached_get_student_master():
    df = robust_api_call(get_student_master, fallback_value=pd.DataFrame())
    return df.copy() if not df.empty else df

def safe_get_teacher_names():
    lst = robust_api_call(get_all_teacher_names, fallback_value=[])
    return list(lst)

def cached_get_textbook_master():
    dct = robust_api_call(get_textbook_master, fallback_value={})
    return dict(dct)

def cached_get_quiz_master():
    dct = robust_api_call(get_quiz_master_dict, fallback_value={})
    return dict(dct)

def cached_get_type_advice():
    dct = robust_api_call(get_type_advice_dict, fallback_value={})
    return dict(dct)

def cached_get_all_logs():
    df = robust_api_call(get_all_logs, fallback_value=pd.DataFrame())
    return df.copy() if not df.empty else df

# 🌟 案B（5枠分割）キー＋体験授業キー＋連続コマ(next_cont_)＋警告確認(warn_ack_)
DRAFT_PREFIXES = (
    "class_date_", "class_type_", 
    "sb_", "sel_student_", "new_name_", "att_", "late_", "sub_", "texts_", "new_usage_text_", 
    "adv_start_", "adv_end_", "adv_unit_", "adv_ranges_num_", "adv_s_", "adv_e_",
    "num_q_", "q_name_", "q_chap_", "q_score_", "w_",
    "cont_", "hw_forgot_", "done_start_", "done_end_", "conc_", "reac_", "hw_texts_", "new_hw_text_", 
    "n_start_", "n_end_", "hw_unit_", "advc_", "p_msg_", "next_h_", "d_s_", "d_e_", "n_s_", "n_e_", "hw_ranges_num_",
    "hw_reason_", "hw_fix_", "bring_", "num_sw_", "sw_text_", "sw_s_", "sw_e_", "next_cont_", "warn_ack_",
    "adv_topic_", "adv_tip_", "adv_hw_", "p_done_", "p_plan_"
)

ATT_CONTINUOUS_AUTO = "出席（連続コマ・報告書省略）"

TIME_SLOTS = [
    "Aコマ目 (9:30~11:00)", "Bコマ目 (11:10~12:40)",
    "0コマ目 (13:10~14:40)", "1コマ目 (14:50~16:20)",
    "2コマ目 (16:40~18:10)", "3コマ目 (18:20~19:50)", "4コマ目 (20:00~21:30)"
]

def _is_safe_draft_value(v):
    if v is None or isinstance(v, (str, int, float, bool, datetime.date, datetime.datetime)):
        return True
    if isinstance(v, list):
        return all(isinstance(x, (str, int, float, bool)) for x in v)
    return False

def _build_main_log_row(date_str, student_id, name, subject, text_name, advanced_p,
                        teacher_name, class_type, attendance, class_slot, advice,
                        parent_msg, next_handover, assigned_p, completed_p,
                        motivation_rank, hw_reason, hw_fix, next_hw_text,
                        next_hw_pages, late_time, concentration, reaction, next_bring):
    """スプレッドシートのA〜X列（24列）を統一生成する"""
    return [
        date_str, student_id, name, subject, text_name, advanced_p,
        teacher_name, class_type, attendance, class_slot, advice,
        parent_msg, next_handover, assigned_p, completed_p,
        motivation_rank, hw_reason, hw_fix, next_hw_text,
        next_hw_pages, late_time, concentration, reaction, next_bring
    ]

def _build_continuous_next_row(date_str, student_id, name, teacher_name,
                               next_class_type, next_class_slot, origin_slot):
    """連続2コマ目用の自動レコード（24列）を生成する"""
    origin_short = origin_slot.split(" ")[0] if origin_slot else "前コマ"
    return _build_main_log_row(
        date_str=date_str,
        student_id=student_id,
        name=name,
        subject="-",
        text_name="-",
        advanced_p="-",
        teacher_name=teacher_name,
        class_type=next_class_type,
        attendance=ATT_CONTINUOUS_AUTO,
        class_slot=next_class_slot,
        advice=f"（{origin_short}からの連続コマ・報告書統合済み）",
        parent_msg="-",
        next_handover="-",
        assigned_p=0,
        completed_p=0,
        motivation_rank="",
        hw_reason="",
        hw_fix="",
        next_hw_text="-",
        next_hw_pages="-",
        late_time=0,
        concentration="-",
        reaction="-",
        next_bring=""
    )

def _render_slot_warnings(slot, warnings: list[str], title: str = ""):
    """指定コンテナ（各入力欄のすぐ上）に警告リストを描画する"""
    if not warnings:
        return
    with slot:
        if title:
            st.warning(f"⚠️ **{title}**\n" + "\n".join([f"- {w}" for w in warnings]))
        elif len(warnings) == 1:
            st.warning(f"⚠️ {warnings[0]}")
        else:
            st.warning("⚠️ **表現・内容チェック：**\n" + "\n".join([f"- {w}" for w in warnings]))

def _collect_peer_reports(b: int, current_i: int, num_students: int) -> list[dict]:
    """同コマ内の別生徒の入力済みコメント（案B：5枠結合後／体験2枠）を収集する"""
    peers = []
    for j in range(num_students):
        if j == current_i:
            continue
        if st.session_state.get(f"saved_flag_{b}_{j}", False):
            continue
        peer_att = st.session_state.get(f"att_{b}_{j}", "出席（通常）")
        if "欠席" in str(peer_att):
            continue

        sel = st.session_state.get(f"sel_student_{b}_{j}")
        if not sel:
            continue
        if sel in ("🆕 新規登録（通常）", "🔰 新規登録（体験）"):
            peer_name = str(st.session_state.get(f"new_name_{b}_{j}", "")).strip()
            peer_is_trial = (sel == "🔰 新規登録（体験）")
        else:
            parts = str(sel).split(" - ")
            peer_name = parts[1].strip() if len(parts) > 1 else str(sel)
            peer_is_trial = False

        if not peer_name:
            continue

        if peer_is_trial:
            clean_adv = str(st.session_state.get(f"advc_{b}_{j}", "")).strip()
            clean_msg = str(st.session_state.get(f"p_msg_{b}_{j}", "")).strip()
        else:
            clean_adv = combine_split_sections([
                st.session_state.get(f"adv_topic_{b}_{j}", ""),
                st.session_state.get(f"adv_tip_{b}_{j}", ""),
                st.session_state.get(f"adv_hw_{b}_{j}", ""),
            ])
            clean_msg = combine_split_sections([
                st.session_state.get(f"p_done_{b}_{j}", ""),
                st.session_state.get(f"p_plan_{b}_{j}", ""),
            ])

        if clean_adv or clean_msg:
            peers.append({
                "name": peer_name,
                "advice": clean_adv,
                "parent_msg": clean_msg,
            })
    return peers

REACTION_HINTS = {
    "原因を分析した": "💡 【ヒント】「なぜ間違えたか」を自分で気づけた姿勢を具体的に褒めると効果的です。",
    "悔しがった": "💡 【ヒント】その向上心を肯定し、次回の目標（リベンジ）にどう繋げたかを書くのがおすすめです。",
    "放置しようとした": "💡 【ヒント】「バツ直しの重要性」をどう伝えて、どう行動を修正させたかを記録しておきましょう。",
    "すぐに答えを見たがった": "💡 【ヒント】すぐに教えず、「どこまで自力で解けたか」を確認し、考えさせるプロセスをどう踏ませたか書きましょう。"
}

def add_tab():
    st.session_state['num_blocks'] = st.session_state.get('num_blocks', 1) + 1

def remove_tab():
    num_blocks = st.session_state.get('num_blocks', 1)
    if num_blocks > 1:
        b_to_delete = num_blocks - 1
        for key in list(st.session_state.keys()):
            if f"_{b_to_delete}" in key:
                del st.session_state[key]
        st.session_state['num_blocks'] = num_blocks - 1

def render_multi_input_page():
    user_id = st.session_state.get('user_id', st.session_state.get('username', 'default_user'))

    with st.sidebar:
        st.header("☁️ クラウド下書き保存")
        st.caption("サーバーがスリープしても、データはスプレッドシートに守られます！")
        
        last_saved_time = st.session_state.get('last_saved_time', None)
        if last_saved_time:
            st.success(f"🕒 最終保存: {last_saved_time}")
        else:
            st.caption("最終保存日時: 未取得（またはデータなし）")
            
        c1, c2 = st.columns(2)
        if c1.button("☁ 保存", use_container_width=True):
            draft = {}
            for k, v in st.session_state.items():
                if (k == "num_blocks" or k.startswith(DRAFT_PREFIXES)) and _is_safe_draft_value(v):
                    draft[k] = v
            
            if not draft or len(draft) < 3:
                st.error("⚠️ 入力データがないため保存をキャンセルしました。")
            else:
                with st.spinner("クラウドへ保存中..."):
                    success, saved_time = robust_api_call(
                        save_draft_to_sheet, username=user_id, draft_data=draft, fallback_value=(False, None)
                    )
                    if success:
                        st.session_state['last_saved_time'] = saved_time
                        st.success("✅ クラウド保存完了！")
                        time.sleep(1.5)
                        st.rerun()
                    else:
                        st.error("保存に失敗しました。")
            
        if c2.button("📂 復元", use_container_width=True):
            with st.spinner("クラウドから復元中..."):
                draft, saved_time = robust_api_call(load_draft_from_sheet, username=user_id, fallback_value=(None, None))
                if draft:
                    for k, v in draft.items():
                        st.session_state[k] = v
                    st.session_state['last_saved_time'] = saved_time
                    st.success("✅ 復元しました！")
                    time.sleep(1.5)
                    st.rerun() 
                else:
                    st.warning("クラウドに保存データがありません")
                    
        if st.button("🗑️ 保存データを削除", use_container_width=True):
            with st.spinner("削除中..."):
                success = robust_api_call(delete_draft_from_sheet, username=user_id, fallback_value=False)
                if success:
                    st.session_state['last_saved_time'] = None
                    st.success("✅ 削除しました！")
                    time.sleep(1.5)
                    st.rerun()
                else:
                    st.error("削除に失敗しました")
        st.divider()
        st.warning("🚨 **【重要】離席時の注意**\n\n一定時間でサーバーがスリープします。**入力途中で離席する際は必ず「☁️ 保存」を押してください！**")

    if last_saved_time:
        st.error("⚠️ **前回中断した入力データがクラウドに残っています！** 続きから入力する場合は、左メニューの「📂 復元」を先に押してください。")

    student_df = cached_get_student_master()
    if not student_df.empty:
        student_options = (student_df['生徒ID'].astype(str) + " - " + student_df['生徒名']).tolist()
    else:
        student_options = []
        st.warning("生徒データが取得できませんでした。")

    teacher_names = safe_get_teacher_names()
    textbook_master = cached_get_textbook_master()
    text_options = list(textbook_master.keys())
    
    quiz_details = cached_get_quiz_master()
    quiz_names = []
    for key in quiz_details.keys():
        if "_" in key:
            q_name = key.split("_", 1)[0]
            if q_name not in quiz_names:
                quiz_names.append(q_name)
    if not quiz_names:
        quiz_names = ["設定なし"]

    df_all_logs = cached_get_all_logs()
    type_advice_dict = cached_get_type_advice()

    st.write("### 🗂️ 授業コマの管理")
    st.caption("💡 2コマ連続の生徒がいる場合は、生徒カード内の **「🔗 次のコマも連続受講」** にチェックを入れて保存してください（2コマ目用の給与記録が自動追加されます）。")
    num_blocks = st.session_state.get('num_blocks', 1)

    col_add, col_del, _ = st.columns([2, 2, 6])
    with col_add:
        st.button("➕ 新しいコマ（タブ）を追加", use_container_width=True, on_click=add_tab)
    with col_del:
        if num_blocks > 1:
            st.button("➖ 最後のタブを削除", use_container_width=True, on_click=remove_tab)

    tabs = st.tabs([f"📝 コマ {b+1}" for b in range(num_blocks)])
    
    single_save_triggered = None
    all_save_triggered = None

    for b in range(num_blocks):
        with tabs[b]:
            with st.container(border=True):
                c1, c2, c3, c4 = st.columns([1.5, 1.5, 1.5, 2])
                
                date = c1.date_input("授業日", datetime.date.today(), key=f"class_date_{b}")
                teacher_name = c2.selectbox("👨‍🏫 担当講師", teacher_names, index=None, placeholder="講師を選択", key=f"sb_teacher_{b}")
                class_type = c3.radio("👥 授業形態", ["1:1", "1:2", "1:3", "1:1(Q)"], horizontal=True, key=f"class_type_{b}")
                class_slot = c4.selectbox("⏰ 授業コマ", TIME_SLOTS, index=None, placeholder="コマを選択", key=f"sb_class_slot_{b}")

            if not teacher_name or not class_slot:
                st.info(f"👆 コマ {b+1} の「担当講師」と「授業コマ」を選択してください。")
                continue 

            # 次のコマを自動特定（最終コマの場合は None）
            slot_idx = TIME_SLOTS.index(class_slot) if class_slot in TIME_SLOTS else -1
            next_class_slot = TIME_SLOTS[slot_idx + 1] if 0 <= slot_idx < len(TIME_SLOTS) - 1 else None
            next_slot_short = next_class_slot.split(" ")[0] if next_class_slot else ""

            num_students = int(class_type.split(":")[1].replace("(Q)", ""))
            
            actual_attendees = 0
            next_cont_attendees = 0
            for temp_i in range(num_students):
                if st.session_state.get(f"saved_flag_{b}_{temp_i}", False):
                    att_status = st.session_state.get(f"saved_att_{b}_{temp_i}", "出席")
                    cont_flag = st.session_state.get(f"saved_next_cont_{b}_{temp_i}", False)
                else:
                    att_status = st.session_state.get(f"att_{b}_{temp_i}", "出席（通常）")
                    cont_flag = st.session_state.get(f"next_cont_{b}_{temp_i}", False)
                if "欠席" not in att_status:
                    actual_attendees += 1
                    if next_class_slot and cont_flag:
                        next_cont_attendees += 1
            
            is_quality = "(Q)" in class_type
            q_suffix = "(Q)" if is_quality else ""
            actual_class_type = f"1:{actual_attendees}{q_suffix}" if actual_attendees > 0 else class_type
            next_actual_class_type = f"1:{max(1, next_cont_attendees)}{q_suffix}"

            st.divider()
            cols = st.columns(num_students)
            input_data_list = []

            for i in range(num_students):
                with cols[i]:
                    with st.container(border=True):
                        is_saved = st.session_state.get(f"saved_flag_{b}_{i}", False)
                        saved_name = st.session_state.get(f"saved_name_{b}_{i}", "生徒")

                        if is_saved:
                            st.success(f"✅ {saved_name} さんの記録は保存済みです。")
                            st.info("💡 修正が必要な場合は、左メニューの「🛠️ 授業記録の修正」から行ってください。")
                        else:
                            student_choices = ["🆕 新規登録（通常）", "🔰 新規登録（体験）"] + student_options
                            selected_student = st.selectbox("生徒名", student_choices, index=None, placeholder="生徒を選択", key=f"sel_student_{b}_{i}")
                            
                            student_id = None
                            name = None
                            is_trial = False

                            if selected_student == "🆕 新規登録（通常）":
                                name = st.text_input("新しい生徒の名前", key=f"new_name_{b}_{i}")
                                student_id = "NEW" 
                            elif selected_student == "🔰 新規登録（体験）":
                                name = st.text_input("体験生徒の名前", key=f"new_name_{b}_{i}")
                                student_id = "TRIAL"
                                is_trial = True 
                            elif selected_student:
                                student_id = selected_student.split(" - ")[0]
                                name = selected_student.split(" - ")[1]

                            if name:
                                student_type_str = ""
                                if not student_df.empty and 'タイプ' in student_df.columns:
                                    row = student_df[student_df['生徒名'] == name]
                                    if not row.empty:
                                        student_type_str = str(row.iloc[0].get('タイプ', ''))
                                
                                if student_type_str and student_type_str.lower() != "nan":
                                    advices = []
                                    for t_key, t_adv in type_advice_dict.items():
                                        if t_key in student_type_str:
                                            advices.append(f"・{t_adv}")
                                    
                                    if advices:
                                        st.info("💡 **指導アドバイス（生徒タイプ別）**\n" + "\n".join(advices))

                                # 🌟 生徒マスタの「保護者配慮メモ」を安全取得（列未追加でもエラーにならない）
                                care_note = get_parent_care_note(student_df, student_id=student_id or "", student_name=name)

                                attendance = st.selectbox("📅 出欠状況", ["出席（通常）", "出席（振替授業を消化）", "欠席（後日振替あり）", "欠席（振替なし）"], key=f"att_{b}_{i}")
                                late_time = st.number_input("⏰ 遅刻時間 (分)", min_value=0, value=0, step=5, key=f"late_{b}_{i}")

                                if "欠席" in attendance:
                                    st.warning("欠席のため、進捗・テスト入力はスキップされます。")
                                    input_data_list.append({
                                        "original_idx": i, 
                                        "student_id": student_id, "name": name, "subject": "-", "text_name": "-", "advanced_p": "-", 
                                        "advanced_p_str": "-", "quiz_records": [], "w_nums_for_sheet": "", "attendance": attendance,
                                        "late_time": late_time, "concentration": "-", "reaction": "-",
                                        "advice": "-", "parent_msg": "-", "next_handover": "-",
                                        "assigned_p": 0, "completed_p": 0, "motivation_rank": 0, 
                                        "next_hw_text": "-", "next_hw_pages": "-", "is_trial": is_trial,
                                        "is_next_continuous": False,
                                        "hw_reason": "", "hw_fix": "", "next_bring": "",
                                        "sw_records": [],
                                        "val_warnings": [],
                                        "warn_ack": True,
                                    })
                                else:
                                    # 🌟 2コマ連続受講チェック（1つの報告書で2コマ分の給与を自動計上）
                                    is_next_continuous = False
                                    if next_class_slot:
                                        is_next_continuous = st.checkbox(
                                            f"🔗 次のコマ（{next_slot_short}）も連続受講（報告書を1つに統合）",
                                            key=f"next_cont_{b}_{i}"
                                        )
                                        if is_next_continuous:
                                            st.caption(f"✅ 保存時に **{next_class_slot}** の給与カウント用記録も自動で追加されます。")

                                    subject = st.selectbox("科目", ["英語", "数学", "国語", "理科", "社会"], index=None, placeholder="科目を選択", key=f"sub_{b}_{i}")
                                    
                                    if not subject:
                                        st.info("👆 科目を選択すると詳細入力が開きます")
                                    else:
                                        assigned_p = 0
                                        completed_p = 0
                                        last_page_num = 0
                                        is_continuous = False
                                        is_hw_forgotten = False
                                        last_advice = ""
                                        last_parent_msg = ""
                                        last_hw_text = ""
                                        last_hw_pages = ""

                                        filtered_text_options = []
                                        for t in text_options:
                                            if "Myeトレ" in t:
                                                if subject in t: 
                                                    filtered_text_options.append(t)
                                            else:
                                                filtered_text_options.append(t)
                                        
                                        with st.expander("🔍 1. 前回データ確認 ＆ 宿題チェック", expanded=not is_trial):
                                            if is_trial:
                                                st.info("🔰 体験生モード：前回の引き継ぎ・宿題確認はスキップされます。")
                                                hw_reason_val = ""
                                                hw_fix_val = ""
                                            else:
                                                last_note, last_hw_text, last_hw_pages, last_page = "", "", "", "0"
                                                last_teacher = "不明"
                                                last_date_str = "過去データなし"
                                                
                                                if not df_all_logs.empty and "APIエラー発生" not in df_all_logs.columns:
                                                    name_col = '生徒名' if '生徒名' in df_all_logs.columns else '名前'
                                                    df_s = df_all_logs[(df_all_logs[name_col] == name) & (df_all_logs['科目'] == subject)].copy()
                                                    if not df_s.empty and '出欠' in df_s.columns:
                                                        df_s = df_s[~df_s['出欠'].astype(str).str.contains('報告書省略', na=False)]
                                                    
                                                    if not df_s.empty:
                                                        df_s['日時'] = pd.to_datetime(df_s['日時'], format='mixed', errors='coerce')
                                                        last_row = df_s.sort_values('日時', ascending=False).iloc[0]
                                                        
                                                        last_teacher = str(last_row.get('担当講師', '不明'))
                                                        last_date_str = last_row['日時'].strftime('%Y/%m/%d') if pd.notna(last_row['日時']) else "不明"
                                                        
                                                        last_note = str(last_row.get('次回への引継ぎ', ''))
                                                        if last_note in ["nan", "", "-"]: last_note = "特になし"
                                                        
                                                        last_hw_text = str(last_row.get('次回の宿題テキスト', ''))
                                                        if last_hw_text in ["nan", "", "-"]: last_hw_text = "なし"
                                                        
                                                        last_hw_pages = str(last_row.get('次回の宿題ページ数', ''))
                                                        if last_hw_pages in ["nan", "", "-"]: last_hw_pages = "なし"
                                                        
                                                        last_page = str(last_row.get('終了ページ', ''))
                                                        if last_page in ["nan", "", "-"]: last_page = "なし"

                                                        raw_last_adv = str(last_row.get('授業アドバイス', last_row.get('アドバイス', '')))
                                                        last_advice = "" if raw_last_adv.strip() in ["nan", "", "-"] else raw_last_adv.strip()

                                                        raw_last_pmsg = str(last_row.get('保護者への連絡', ''))
                                                        last_parent_msg = "" if raw_last_pmsg.strip() in ["nan", "", "-"] else raw_last_pmsg.strip()
                                                
                                                last_page_num = int(last_page) if str(last_page).isdigit() else 0
                                                
                                                formatted_last_page = str(last_page).replace('\n', '  \n')
                                                formatted_last_hw_pages = str(last_hw_pages).replace('\n', '  \n')

                                                st.markdown(f"**📅 前回: {last_date_str} （👨‍🏫 担当: {last_teacher}先生）**")
                                                st.info(
                                                    f"📖 **前回の進捗:** {formatted_last_page}  \n"
                                                    f"📚 **出した宿題:** {last_hw_text}  \n"
                                                    f"🎯 **宿題範囲:** {formatted_last_hw_pages}  \n\n"
                                                    f"💬 **引継ぎメモ:** \n{last_note}"
                                                )
                                                
                                                assigned_hw_list = []
                                                if str(last_hw_pages).strip() and str(last_hw_pages).strip() not in ["-", "なし"]:
                                                    for line in str(last_hw_pages).split('\n'):
                                                        match = re.search(r'(?:(.*?)[:：]\s*)?[P\.]*(\d+)\s*[〜~-]\s*(\d+)', line)
                                                        if match:
                                                            t_name = match.group(1) or str(last_hw_text).split('、')[0]
                                                            a_start, a_end = int(match.group(2)), int(match.group(3))
                                                            if a_end >= a_start:
                                                                pages = a_end - a_start + 1
                                                                assigned_p += pages
                                                                assigned_hw_list.append({"text": t_name.strip(), "start": a_start, "end": a_end, "pages": pages})

                                                st.write("📝 **今回の宿題達成状況**")
                                                
                                                c_chk1, c_chk2 = st.columns(2)
                                                with c_chk1:
                                                    is_continuous = st.checkbox("🔄 前回を引き継ぐ", key=f"cont_{b}_{i}")
                                                with c_chk2:
                                                    is_hw_forgotten = st.checkbox("❌ 忘れた・やってない", key=f"hw_forgot_{b}_{i}")
                                                
                                                if is_continuous:
                                                    st.caption("※次回の宿題指示にそのまま引き継ぎします。")
                                                    assigned_p = 0 
                                                elif is_hw_forgotten:
                                                    completed_p = 0
                                                else:
                                                    if not assigned_hw_list:
                                                        st.caption("※手動入力欄")
                                                        c_hw1, c_hw2 = st.columns(2)
                                                        with c_hw1:
                                                            done_start = st.number_input("やった開始P", min_value=0, value=0, key=f"done_start_{b}_{i}")
                                                        with c_hw2:
                                                            done_end = st.number_input("やった終了P", min_value=0, value=0, key=f"done_end_{b}_{i}")
                                                        if done_end >= done_start and done_end > 0:
                                                            completed_p = done_end - done_start + 1
                                                    else:
                                                        for h_idx, hw in enumerate(assigned_hw_list):
                                                            st.caption(f"📘 {hw['text']} (指示: P.{hw['start']}〜{hw['end']})")
                                                            c_hw1, c_hw2 = st.columns(2)
                                                            with c_hw1:
                                                                d_start = st.number_input("やった開始P", min_value=0, value=hw['start'], key=f"d_s_{b}_{i}_{h_idx}")
                                                            with c_hw2:
                                                                d_end = st.number_input("やった終了P", min_value=0, value=hw['end'], key=f"d_e_{b}_{i}_{h_idx}")
                                                            
                                                            if d_end >= d_start and d_end > 0:
                                                                completed_p += (d_end - d_start + 1)
                                                        
                                                st.caption(f"📊 出した宿題: **{assigned_p}** P / やった宿題: **{completed_p}** P")

                                                hw_reason_val = ""
                                                hw_fix_val = ""
                                                
                                                if (assigned_p > 0 and completed_p < assigned_p) or is_hw_forgotten:
                                                    st.warning("⚠️ 宿題が未達成です。原因の分析と修正策を記録してください。")
                                                    r_col1, r_col2 = st.columns(2)
                                                    
                                                    with r_col1:
                                                        reason_sel = st.selectbox("未達成の理由", ["", "難易度(難しかった)", "文量(多かった)", "時間管理(サボり・多忙)", "事故(体調・急用)", "その他"], key=f"hw_reason_sel_{b}_{i}")
                                                        if reason_sel == "その他":
                                                            reason_other = st.text_input("理由（その他）", key=f"hw_reason_other_{b}_{i}")
                                                            hw_reason_val = f"その他: {reason_other}" if reason_other else "その他"
                                                        else:
                                                            hw_reason_val = reason_sel
                                                    
                                                    with r_col2:
                                                        fix_sel = st.selectbox("本日の修正策", ["", "文量調整(減らす)", "期限延長(スライド)", "内容変更(基礎へ戻る)", "再約束(マインドセット)", "その他"], key=f"hw_fix_sel_{b}_{i}")
                                                        if fix_sel == "その他":
                                                            fix_other = st.text_input("修正策（その他）", key=f"hw_fix_other_{b}_{i}")
                                                            hw_fix_val = f"その他: {fix_other}" if fix_other else "その他"
                                                        else:
                                                            hw_fix_val = fix_sel

                                        with st.expander("🎒 2. 学校ワーク進捗の記録（任意）", expanded=True):
                                            st.caption("授業中に学校のワーク等を進めた場合は、ページ数を記録してください。")
                                            
                                            num_sw = st.number_input("登録するワークの数", min_value=0, max_value=5, value=0, step=1, key=f"num_sw_{b}_{i}")
                                            sw_records = []
                                            
                                            if num_sw > 0:
                                                for sw_idx in range(num_sw):
                                                    st.write(f"**【ワーク {sw_idx + 1}】**")
                                                    sw_text_val = st.selectbox("対象のテキスト・ワーク", [""] + filtered_text_options, key=f"sw_text_{b}_{i}_{sw_idx}")
                                                    
                                                    c_sw1, c_sw2 = st.columns(2)
                                                    with c_sw1:
                                                        sw_start_val = st.number_input("開始ページ", min_value=0, value=0, key=f"sw_s_{b}_{i}_{sw_idx}")
                                                    with c_sw2:
                                                        sw_end_val = st.number_input("終了ページ", min_value=0, value=0, key=f"sw_e_{b}_{i}_{sw_idx}")
                                                    
                                                    if sw_text_val and sw_end_val >= sw_start_val and sw_end_val > 0:
                                                        st.success(f"📌 {sw_text_val} (P.{sw_start_val} 〜 P.{sw_end_val}) を記録予定です")
                                                        sw_records.append({
                                                            "text": sw_text_val,
                                                            "start": sw_start_val,
                                                            "end": sw_end_val
                                                        })
                                                st.write("")

                                        with st.expander("📚 3. 今回の授業進捗 ＆ 💯 小テスト", expanded=True):
                                            st.write("📚 **使用テキストと進捗**")
                                            usage_text_options = ["🆕 新規テキスト入力"] + filtered_text_options
                                            selected_texts = st.multiselect("使用テキスト (複数可)", usage_text_options, key=f"texts_{b}_{i}")
                                            
                                            if "🆕 新規テキスト入力" in selected_texts:
                                                new_usage_text = st.text_input("📝 新しいテキスト名を入力", key=f"new_usage_text_{b}_{i}")
                                                if new_usage_text:
                                                    robust_api_call(add_new_textbook, new_usage_text)
                                                    selected_texts.remove("🆕 新規テキスト入力")
                                                    if new_usage_text not in selected_texts:
                                                        selected_texts.append(new_usage_text)
                                                    get_textbook_master.clear()

                                            advanced_p_list = []
                                            if selected_texts and "🆕 新規テキスト入力" not in selected_texts:
                                                text_name_str = "、".join(selected_texts)
                                                for t_idx, text_name in enumerate(selected_texts):
                                                    st.caption(f"📘 {text_name} の進捗")
                                                    
                                                    if "Myeトレ" in text_name:
                                                        units_raw = textbook_master.get(text_name, {})
                                                        
                                                        if isinstance(units_raw, dict):
                                                            unit_options = [str(v).strip() if str(v).strip() else str(k).strip() for k, v in units_raw.items()]
                                                        elif isinstance(units_raw, str):
                                                            unit_options = [u.strip() for u in units_raw.replace('、', ',').split(',') if u.strip()]
                                                        elif isinstance(units_raw, list):
                                                            unit_options = [str(u).strip() for u in units_raw if str(u).strip() != ""]
                                                        else:
                                                            unit_options = []
                                                        
                                                        adv_units = st.multiselect("実施した単元を選択してください (複数可)", unit_options, key=f"adv_unit_{b}_{i}_{t_idx}")
                                                        
                                                        if adv_units:
                                                            advanced_p_list.append(f"{text_name}: {', '.join(adv_units)}")
                                                        else:
                                                            advanced_p_list.append(f"{text_name}: -")
                                                    else:
                                                        num_adv_ranges = st.number_input(f"進捗の範囲の数 (飛び石対応)", min_value=1, max_value=5, value=1, key=f"adv_ranges_num_{b}_{i}_{t_idx}")
                                                        
                                                        has_valid_range = False
                                                        for r_idx in range(num_adv_ranges):
                                                            a_s_col, a_e_col = st.columns(2)
                                                            default_start = last_page_num if r_idx == 0 else 0
                                                            
                                                            adv_start = a_s_col.number_input(f"開始P ({r_idx+1})", min_value=0, value=default_start, key=f"adv_s_{b}_{i}_{t_idx}_{r_idx}")
                                                            adv_end = a_e_col.number_input(f"終了P ({r_idx+1})", min_value=0, value=default_start, key=f"adv_e_{b}_{i}_{t_idx}_{r_idx}")
                                                            
                                                            if adv_end >= adv_start and adv_end > 0:
                                                                advanced_p_list.append(f"{text_name}: P.{adv_start}〜{adv_end}")
                                                                has_valid_range = True
                                                        
                                                        if not has_valid_range:
                                                            advanced_p_list.append(f"{text_name}: -")
                                                
                                                advanced_p_str = "\n".join(advanced_p_list)
                                            else:
                                                text_name_str = "-"
                                                advanced_p_str = "-"
                                                st.info("👆 テキストを選択すると進捗入力欄が表示されます")
                                            
                                            st.divider()
                                            
                                            num_quizzes = st.number_input("💯 小テスト実施回数", min_value=0, max_value=5, value=0, step=1, key=f"num_q_{b}_{i}")
                                            quiz_records = []
                                            w_nums_for_sheet_list = []
                                            current_quiz_pts = 0 
                                            
                                            if num_quizzes > 0:
                                                for q_idx in range(num_quizzes):
                                                    with st.container(border=True):
                                                        st.write(f"**【小テスト {q_idx + 1}】**")
                                                        q_name = st.selectbox(f"テストの種類", quiz_names, index=None, placeholder="小テストを選択", key=f"q_name_{b}_{i}_{q_idx}")
                                                        
                                                        current_max = 100 
                                                        if q_name:
                                                            matched_marks = [v["full_marks"] for k, v in quiz_details.items() if k.startswith(f"{q_name}_")]
                                                            if matched_marks:
                                                                current_max = int(pd.Series(matched_marks).mode()[0])

                                                        col_q1, col_q2 = st.columns(2)
                                                        with col_q1:
                                                            target_chap = st.number_input(f"実施した単元/回", min_value=1, value=1, step=1, key=f"q_chap_{b}_{i}_{q_idx}")
                                                        with col_q2:
                                                            score = st.number_input(f"点数 (/{current_max}点満点)", min_value=0, max_value=current_max, value=current_max, step=1, key=f"q_score_{b}_{i}_{q_idx}")
                                                        
                                                        w_nums = st.text_input(f"ミス問題番号 (任意)", key=f"w_{b}_{i}_{q_idx}")
                                                        
                                                        quiz_records.append({
                                                            "quiz_name": q_name or "不明",
                                                            "unit": target_chap,
                                                            "score": score,
                                                            "full_marks": current_max,
                                                        })
                                                        if w_nums:
                                                            w_nums_for_sheet_list.append(w_nums)
                                                        current_quiz_pts += calculate_quiz_points(score, q_name, quiz_details)
                                            
                                            w_nums_for_sheet = ",".join(w_nums_for_sheet_list)
                                            today_hw_rate = calculate_hw_rate(assigned_p, completed_p)
                                            motivation_rank = calculate_motivation_rank(today_hw_rate, current_quiz_pts, 0)

                                        with st.expander("🧠 4. 授業の様子 ＆ 🚀 次回の宿題・コメント", expanded=True):
                                            st.write("🧠 **授業中の様子・評価**")
                                            col_eval1, col_eval2 = st.columns(2)
                                            with col_eval1:
                                                concentration = st.selectbox("集中力", ["超集中", "前向き", "疲労気味", "ムラあり", "集中できない"], index=None, placeholder="選択してください", key=f"conc_{b}_{i}")
                                            with col_eval2:
                                                reaction = st.selectbox("ミスへの反応", ["原因を分析した", "悔しがった", "放置しようとした", "すぐに答えを見たがった"], index=None, placeholder="選択してください", key=f"reac_{b}_{i}")
                                            
                                            st.divider()

                                            selected_hw_text_str = "-"
                                            next_hw_pages_str = "-"
                                            
                                            if is_trial:
                                                st.info("🔰 体験生モード：次回の宿題指示はスキップされます。")
                                            else:
                                                st.write("🚀 **次回の宿題指示**")
                                                if is_continuous:
                                                    selected_hw_text_str = str(last_hw_text)
                                                    next_hw_pages_str = str(last_hw_pages)
                                                    st.info(f"🔄 【自動引き継ぎ】\n📚 テキスト: **{selected_hw_text_str}**\n🎯 範囲: \n{next_hw_pages_str}")
                                                else:
                                                    selected_hw_texts = st.multiselect("次回の宿題テキスト (複数可)", filtered_text_options, key=f"hw_texts_{b}_{i}")

                                                    next_hw_pages_list = []
                                                    if selected_hw_texts:
                                                        for t_idx, hw_text in enumerate(selected_hw_texts):
                                                            st.write(f"📘 **{hw_text}** の宿題")
                                                            
                                                            if "Myeトレ" in hw_text:
                                                                units_raw = textbook_master.get(hw_text, {})
                                                                
                                                                if isinstance(units_raw, dict):
                                                                    unit_options = [str(v).strip() if str(v).strip() else str(k).strip() for k, v in units_raw.items()]
                                                                elif isinstance(units_raw, str):
                                                                    unit_options = [u.strip() for u in units_raw.replace('、', ',').split(',') if u.strip()]
                                                                elif isinstance(units_raw, list):
                                                                    unit_options = [str(u).strip() for u in units_raw if str(u).strip() != ""]
                                                                else:
                                                                    unit_options = []
                                                                
                                                                hw_units = st.multiselect("宿題にする単元を選択してください (複数可)", unit_options, key=f"hw_unit_{b}_{i}_{t_idx}")
                                                                if hw_units:
                                                                    next_hw_pages_list.append(f"{hw_text}: {', '.join(hw_units)}")
                                                            else:
                                                                num_ranges = st.number_input(f"出す範囲の数 (飛び石対応)", min_value=1, max_value=5, value=1, key=f"hw_ranges_num_{b}_{i}_{t_idx}")
                                                                
                                                                for r_idx in range(num_ranges):
                                                                    n_s_col, n_e_col = st.columns(2)
                                                                    next_start = n_s_col.number_input(f"開始P ({r_idx+1})", min_value=0, value=0, key=f"n_s_{b}_{i}_{t_idx}_{r_idx}")
                                                                    next_end = n_e_col.number_input(f"終了P ({r_idx+1})", min_value=0, value=0, key=f"n_e_{b}_{i}_{t_idx}_{r_idx}")
                                                                    
                                                                    if next_end >= next_start and next_end > 0:
                                                                        next_hw_pages_list.append(f"{hw_text}: P.{next_start}〜{next_end}")
                                                        
                                                        next_hw_pages_str = "\n".join(next_hw_pages_list) if next_hw_pages_list else "-"
                                                        selected_hw_text_str = "、".join(selected_hw_texts)
                                                    else:
                                                        st.info("👆 テキストを選択するとページ入力欄が表示されます")

                                            st.divider()
                                            st.write("🎒 **次回の持ち物**")
                                            next_bring_val = st.text_input(
                                                "必要な持ち物（テキスト、プリント、ノートなど）", 
                                                key=f"bring_{b}_{i}", 
                                                placeholder="例: 数学の教科書、過去問プリント"
                                            )

                                            st.divider()

                                            # 🌟 保護者配慮メモ（生徒マスタに記入がある場合のみ、コメント欄の真上に常時ピン留め）
                                            if care_note:
                                                st.error(f"🚨 **【保護者配慮メモ（必読・非公開）】**\n\n{care_note}")

                                            # 🔎 誤記防止用：当日選んだテキスト名・小テスト名をすぐ上に表示
                                            ref_parts = []
                                            if text_name_str and text_name_str != "-":
                                                ref_parts.append(f"📚 {text_name_str}")
                                            if quiz_records:
                                                q_ref = " / ".join([f"{q['quiz_name']}({q['score']}/{q['full_marks']}点)" for q in quiz_records])
                                                ref_parts.append(f"💯 {q_ref}")
                                            if ref_parts:
                                                st.caption("🔎 名称ミス防止（本日データ）：" + " ｜ ".join(ref_parts))

                                            # 📖 NG表現 → 言い換え辞典（常設アコーディオン）
                                            with st.expander("📖 NG表現 → 言い換え辞典（迷ったら確認）", expanded=False):
                                                st.markdown(REPHRASE_GUIDE_MARKDOWN)

                                            if reaction in REACTION_HINTS:
                                                st.markdown(
                                                    f"<div style='font-size: 0.9em; color: #555; background-color: #F0F8FF; padding: 8px; border-radius: 5px; margin-bottom: 5px;'>{REACTION_HINTS[reaction]}</div>",
                                                    unsafe_allow_html=True
                                                )

                                            has_next_hw = False if is_trial else ((selected_hw_text_str not in ["", "-"]) or is_continuous)
                                            has_low_quiz = any(
                                                (q.get("full_marks", 100) > 0 and (q.get("score", 0) / q.get("full_marks", 100)) < 0.8)
                                                for q in quiz_records
                                            )
                                            has_hw_unmet = False if is_trial else ((assigned_p > 0 and completed_p < assigned_p) or is_hw_forgotten)

                                            handover_key = f"next_h_{b}_{i}"
                                            adv_topic = ""
                                            adv_tip = ""
                                            adv_hw = ""
                                            p_done = ""
                                            p_plan = ""
                                            trial_advice = ""
                                            trial_parent = ""

                                            # 各入力欄・各セクションの「すぐ上」に警告を差し込むためのコンテナ枠
                                            adv_group_warn_slot = None
                                            adv_topic_warn_slot = None
                                            adv_tip_warn_slot = None
                                            adv_hw_warn_slot = None
                                            par_group_warn_slot = None
                                            p_done_warn_slot = None
                                            p_plan_warn_slot = None
                                            trial_adv_warn_slot = None
                                            trial_par_warn_slot = None

                                            if is_trial:
                                                st.write("💬 **体験授業コメント（保護者へ送信・です/ます調）**")

                                                adv_group_warn_slot = st.container()
                                                trial_adv_warn_slot = st.container()
                                                trial_advice = st.text_area("🌟 生徒の長所・褒めた点", height=95, key=f"advc_{b}_{i}")

                                                par_group_warn_slot = st.container()
                                                trial_par_warn_slot = st.container()
                                                trial_parent = st.text_area("👪 保護者へお伝えしたいこと", height=95, key=f"p_msg_{b}_{i}")

                                                next_handover = st.text_area(
                                                    "🔒 入塾に向けた課題・特記事項（保護者には送信されません）",
                                                    height=85,
                                                    key=handover_key,
                                                    placeholder="例：計算は丁寧だが文章題に苦手意識あり。次回は図を描く指導から（保護者非公開）"
                                                )
                                            else:
                                                # ==========================================
                                                # 🧩 案B確定：5枠分割UI（各枠のすぐ上に警告表示）
                                                # ==========================================
                                                st.write("🗣️ **学習アドバイス（保護者へ送信・です/ます調）**")
                                                st.caption("📝 各枠に入力すると、保存時に自然な段落へ自動結合されます（全枠空欄のままでも保存可）。")

                                                adv_group_warn_slot = st.container()

                                                adv_topic_warn_slot = st.container()
                                                adv_topic = st.text_area(
                                                    "① 本日扱った内容と課題",
                                                    height=72,
                                                    key=f"adv_topic_{b}_{i}",
                                                    placeholder="例：進行形の作り方を扱いました。ingをつけるルールにまだ迷う場面がありました。"
                                                )

                                                adv_tip_warn_slot = st.container()
                                                adv_tip = st.text_area(
                                                    "② 具体的な解き方・覚え方のコツ（★重要）",
                                                    height=72,
                                                    key=f"adv_tip_{b}_{i}",
                                                    placeholder="例：単語の最後がeで終わるときはeを消してingをつける手順を順番に確認しましょう。"
                                                )

                                                hw_box_label = (
                                                    "③ 宿題・今後の演習で意識すること"
                                                    if has_next_hw
                                                    else "③ 今後の演習で意識すること（宿題なしのため任意）"
                                                )
                                                adv_hw_warn_slot = st.container()
                                                adv_hw = st.text_area(
                                                    hw_box_label,
                                                    height=72,
                                                    key=f"adv_hw_{b}_{i}",
                                                    placeholder="例：宿題でも元の動詞の形を隣にメモしてからingを付けることを意識してみてください。"
                                                )

                                                st.write("📢 **本日の様子・ご連絡事項（保護者へ送信・です/ます調）**")

                                                par_group_warn_slot = st.container()

                                                p_done_warn_slot = st.container()
                                                p_done = st.text_area(
                                                    "① 本日の内容とできたこと・様子",
                                                    height=72,
                                                    key=f"p_done_{b}_{i}",
                                                    placeholder="例：本日は進行形の文法を行いました。解説後は自分でミスに気づいて書き直せていました。"
                                                )

                                                plan_box_label = (
                                                    "② 課題と今後の進め方・塾でのフォロー（⚠️小テスト/宿題フォロー推奨）"
                                                    if (has_low_quiz or has_hw_unmet)
                                                    else "② 課題と今後の進め方（塾での方針）"
                                                )
                                                p_plan_warn_slot = st.container()
                                                p_plan = st.text_area(
                                                    plan_box_label,
                                                    height=72,
                                                    key=f"p_plan_{b}_{i}",
                                                    placeholder="例：基本単語の定着が課題のため、次回からキクタンを1から実施して基礎を固めていきます。"
                                                )

                                                next_handover = st.text_area(
                                                    "🔒 次回への引継ぎ事項・校舎内メモ（保護者には送信されません）",
                                                    height=95,
                                                    key=handover_key,
                                                    placeholder="例：次回小テスト〇章→テキストP.〇〇から。点数が低く落ち込み気味なので最初に褒めてほしい（保護者非公開）"
                                                )

                                            # 🛡️ リアルタイム品質チェック（5枠それぞれに警告を分離・必須ブロックなし）
                                            peer_reports = _collect_peer_reports(b, i, num_students)

                                            guard_res = evaluate_split_report_quality(
                                                adv_topic=adv_topic,
                                                adv_tip=adv_tip,
                                                adv_hw=adv_hw,
                                                p_done=p_done,
                                                p_plan=p_plan,
                                                subject=subject,
                                                is_trial=is_trial,
                                                trial_advice=trial_advice,
                                                trial_parent=trial_parent,
                                                has_next_hw=has_next_hw,
                                                has_low_quiz=has_low_quiz,
                                                has_hw_unmet=has_hw_unmet,
                                                last_advice=last_advice,
                                                last_parent_msg=last_parent_msg,
                                                peer_reports=peer_reports,
                                                is_group_class=False,
                                            )

                                            advice = guard_res["advice"]
                                            parent_msg = guard_res["parent_msg"]
                                            field_warnings = guard_res["field_warnings"]
                                            adv_group_warnings = guard_res["advice_group_warnings"]
                                            par_group_warnings = guard_res["parent_group_warnings"]
                                            common_warnings = guard_res["common_warnings"]
                                            val_warnings = guard_res["all_warnings"]

                                            # 👆 各入力欄・セクションの「すぐ上」に該当警告を差し込み表示
                                            _render_slot_warnings(adv_group_warn_slot, adv_group_warnings)
                                            _render_slot_warnings(par_group_warn_slot, par_group_warnings)

                                            if is_trial:
                                                _render_slot_warnings(trial_adv_warn_slot, field_warnings["trial_advice"])
                                                _render_slot_warnings(trial_par_warn_slot, field_warnings["trial_parent"])
                                            else:
                                                _render_slot_warnings(adv_topic_warn_slot, field_warnings["adv_topic"])
                                                _render_slot_warnings(adv_tip_warn_slot, field_warnings["adv_tip"])
                                                _render_slot_warnings(adv_hw_warn_slot, field_warnings["adv_hw"])
                                                _render_slot_warnings(p_done_warn_slot, field_warnings["p_done"])
                                                _render_slot_warnings(p_plan_warn_slot, field_warnings["p_plan"])

                                            if common_warnings:
                                                st.warning(
                                                    "⚠️ **両欄の共通チェック：**\n"
                                                    + "\n".join([f"- {w}" for w in common_warnings])
                                                )

                                            warn_ack = True
                                            if val_warnings:
                                                warn_ack = st.checkbox(
                                                    f"上記の警告（計{len(val_warnings)}件）を確認しました（このまま保存する）",
                                                    key=f"warn_ack_{b}_{i}"
                                                )

                                            # 📱 結合後の見え方をその場で確認できる送信プレビュー
                                            if advice or parent_msg:
                                                with st.expander("📱 保護者への送信プレビュー（結合後）", expanded=False):
                                                    h_adv = REPORT_HEADING_TRIAL_ADVICE if is_trial else REPORT_HEADING_ADVICE
                                                    h_par = REPORT_HEADING_TRIAL_PARENT if is_trial else REPORT_HEADING_PARENT
                                                    if advice:
                                                        st.markdown(f"**{h_adv}**\n\n" + advice.replace("\n", "  \n"))
                                                    if parent_msg:
                                                        st.markdown(f"**{h_par}**\n\n" + parent_msg.replace("\n", "  \n"))


                                        input_data_list.append({
                                            "original_idx": i, 
                                            "student_id": student_id, "name": name, "subject": subject, "text_name": text_name_str,
                                            "advanced_p": advanced_p_str, "quiz_records": quiz_records, 
                                            "w_nums_for_sheet": w_nums_for_sheet, "attendance": attendance,
                                            "late_time": late_time, "concentration": concentration or "-", "reaction": reaction or "-",
                                            "advice": advice, "parent_msg": parent_msg, "next_handover": next_handover,
                                            "assigned_p": assigned_p, "completed_p": completed_p, "advanced_p_str": advanced_p_str,
                                            "motivation_rank": motivation_rank, 
                                            "next_hw_text": selected_hw_text_str, 
                                            "next_hw_pages": next_hw_pages_str,
                                            "is_trial": is_trial,
                                            "is_next_continuous": is_next_continuous,
                                            "hw_reason": hw_reason_val,
                                            "hw_fix": hw_fix_val,
                                            "next_bring": next_bring_val,
                                            "sw_records": sw_records,
                                            "val_warnings": val_warnings,
                                            "warn_ack": warn_ack,
                                        })

                                        st.write("")
                                        
                                        # ==========================================
                                        # 👤 【個別保存】の処理（連続コマON時は2行一括送信）
                                        # ==========================================
                                        single_btn_label = f"👤 {name} の記録を保存（連続2コマ分）" if (is_next_continuous and next_class_slot) else f"👤 {name} の記録だけを個別に保存"
                                        if st.button(single_btn_label, key=f"save_single_{b}_{i}", use_container_width=True):
                                            if val_warnings and not warn_ack:
                                                st.warning("⚠️ 各入力欄のすぐ上に出ている黄色枠の警告を修正するか、「上記の警告を確認しました」にチェックを入れてから保存してください。")
                                            else:
                                                with st.status(f"{name} のデータを保存中...", expanded=True) as status:
                                                    date_str_s = date.strftime("%Y/%m/%d") if hasattr(date, 'strftime') else str(date)

                                                    if is_next_continuous and next_class_slot:
                                                        main_row = _build_main_log_row(
                                                            date_str_s, student_id, name, subject, text_name_str, advanced_p_str,
                                                            teacher_name, actual_class_type, attendance, class_slot, advice,
                                                            parent_msg, next_handover, assigned_p, completed_p, motivation_rank,
                                                            hw_reason_val, hw_fix_val, selected_hw_text_str, next_hw_pages_str,
                                                            late_time, concentration or "-", reaction or "-", next_bring_val
                                                        )
                                                        cont_row = _build_continuous_next_row(
                                                            date_str_s, student_id, name, teacher_name,
                                                            next_actual_class_type, next_class_slot, class_slot
                                                        )
                                                        success = robust_api_call(
                                                            save_logs_to_spreadsheet, [main_row, cont_row], fallback_value=False
                                                        )
                                                    else:
                                                        success = robust_api_call(
                                                            save_to_spreadsheet,
                                                            student_id=student_id, name=name, subject=subject, text_name=text_name_str,
                                                            advanced_p=advanced_p_str, quiz_records=[], date=date, 
                                                            teacher_name=teacher_name, class_type=actual_class_type,
                                                            attendance=attendance, class_slot=class_slot, advice=advice, parent_msg=parent_msg,
                                                            next_handover=next_handover, assigned_p=assigned_p, completed_p=completed_p, 
                                                            motivation_rank=motivation_rank, next_hw_text=selected_hw_text_str,
                                                            next_hw_pages=next_hw_pages_str, late_time=late_time,        
                                                            concentration=concentration or "-", reaction=reaction or "-",
                                                            hw_reason=hw_reason_val, hw_fix=hw_fix_val, next_bring=next_bring_val,
                                                            fallback_value=False 
                                                        )

                                                    if success: 
                                                        if sw_records:
                                                            sw_single_rows = []
                                                            for sw_rec in sw_records:
                                                                sw_single_rows.append([
                                                                    date_str_s, student_id, name, subject, sw_rec["text"], sw_rec["start"], sw_rec["end"], teacher_name
                                                                ])
                                                            robust_api_call(save_school_work_progress_logs, sw_single_rows)

                                                        if quiz_records and len(quiz_records) > 0:
                                                            single_quiz_rows = []
                                                            slot_short = class_slot.split(" ")[0] if class_slot else "授業内"
                                                            for q in quiz_records:
                                                                single_quiz_rows.append([
                                                                    date_str_s, name, q["quiz_name"], q["unit"], q["score"], "", slot_short
                                                                ])
                                                            robust_api_call(save_quizzes_to_dedicated_sheet, single_quiz_rows)
                                                        
                                                        if attendance != "欠席（振替なし）" and "欠席" not in attendance and not is_trial:
                                                            try:
                                                                robust_api_call(update_student_homework_rate, name, subject, assigned_p, completed_p)
                                                            except Exception:
                                                                pass 
                                                        
                                                        status.update(label="保存完了！", state="complete", expanded=False)
                                                        if is_next_continuous and next_class_slot:
                                                            st.success(f"✅ {name} の記録（{class_slot.split(' ')[0]} ＋ 連続 {next_slot_short}）を保存しました！")
                                                        else:
                                                            st.success(f"✅ {name} の記録を保存しました！")
                                                        
                                                        st.session_state[f"saved_flag_{b}_{i}"] = True
                                                        st.session_state[f"saved_name_{b}_{i}"] = name
                                                        st.session_state[f"saved_att_{b}_{i}"] = attendance
                                                        st.session_state[f"saved_next_cont_{b}_{i}"] = is_next_continuous
                                                        single_save_triggered = True
                                                    else:
                                                        status.update(label="保存失敗", state="error", expanded=True)
                                                        st.error(f"❌ {name} の保存に失敗しました。通信状況を確認して再度お試しください。")

            st.divider()
            
            if len(input_data_list) > 0:
                if actual_attendees < num_students and actual_attendees > 0:
                    st.info(f"💡 タブ内に欠席者がいるため、実際の授業形態は「{actual_class_type}」として記録されます。")

                if next_class_slot and next_cont_attendees > 0:
                    st.info(f"🔗 **連続コマ自動登録あり**: 保存時に **{next_class_slot}** に **{next_cont_attendees}名（{next_actual_class_type}）** 分の給与カウント用記録が自動追加されます。")

                btn_label = f"🚀 コマ {b+1} の全員の記録をまとめて保存する" if len(input_data_list) == num_students else f"🚀 コマ {b+1} の【未保存の {len(input_data_list)}名】をまとめて保存する"

                # ==========================================
                # 🚀 【全員まとめて保存】完全バルク対応版（連続コマ自動生成含む）
                # ==========================================
                if st.button(btn_label, type="primary", key=f"save_all_{b}", use_container_width=True):
                    unacked_students = []
                    for data in input_data_list:
                        idx_chk = data["original_idx"]
                        if st.session_state.get(f"saved_flag_{b}_{idx_chk}", False) or "欠席" in data.get("attendance", ""):
                            continue
                        if data.get("val_warnings") and not data.get("warn_ack", True):
                            unacked_students.append(f"{data['name']}（警告{len(data['val_warnings'])}件が未確認）")

                    if unacked_students:
                        st.warning(
                            "⚠️ 表現チェックが未確認の生徒がいるため一括保存を待機しました。各入力欄のすぐ上に出ている警告を修正するか、確認チェックを入れてから再度押してください：\n- "
                            + "\n- ".join(unacked_students)
                        )
                    else:
                        with st.status("データを保存中...", expanded=True) as status:
                            
                            all_main_log_rows = []
                            all_continuous_next_rows = []
                            all_class_quiz_rows = []
                            all_school_work_rows = []
                            pending_updates = []
                            absent_indices = []
                            
                            date_str = date.strftime("%Y/%m/%d") if hasattr(date, 'strftime') else str(date)
                            
                            for data in input_data_list:
                                options_idx = data["original_idx"]
                                
                                if st.session_state.get(f"saved_flag_{b}_{options_idx}", False):
                                    continue

                                if "欠席" in data.get("attendance", ""):
                                    absent_indices.append((options_idx, data.get("name", "生徒"), data.get("attendance", "")))
                                    continue

                                all_main_log_rows.append(_build_main_log_row(
                                    date_str,
                                    data.get("student_id", ""),
                                    data.get("name", ""),
                                    data.get("subject", ""),
                                    data.get("text_name_str", data.get("text_name", "")),
                                    data.get("advanced_p_str", ""),
                                    teacher_name,
                                    actual_class_type,
                                    data.get("attendance", ""),
                                    class_slot,
                                    data.get("advice", ""),
                                    data.get("parent_msg", ""),
                                    data.get("next_handover", ""),
                                    data.get("assigned_p", 0),
                                    data.get("completed_p", 0),
                                    data.get("motivation_rank", ""),
                                    data.get("hw_reason", ""),
                                    data.get("hw_fix", ""),
                                    data.get("next_hw_text", ""),
                                    data.get("next_hw_pages", ""),
                                    data.get("late_time", ""),
                                    data.get("concentration", ""),
                                    data.get("reaction", ""),
                                    data.get("next_bring", "")
                                ))

                                # 🌟 連続コマチェックONの生徒は、次のコマ用レコードを自動生成
                                if next_class_slot and data.get("is_next_continuous"):
                                    all_continuous_next_rows.append(_build_continuous_next_row(
                                        date_str=date_str,
                                        student_id=data.get("student_id", ""),
                                        name=data.get("name", ""),
                                        teacher_name=teacher_name,
                                        next_class_type=next_actual_class_type,
                                        next_class_slot=next_class_slot,
                                        origin_slot=class_slot
                                    ))

                                if data.get("quiz_records") and len(data["quiz_records"]) > 0:
                                    slot_short = class_slot.split(" ")[0] if class_slot else "授業内"
                                    for q in data["quiz_records"]:
                                        all_class_quiz_rows.append([
                                            date_str, data["name"], q["quiz_name"], q["unit"], q["score"], "", slot_short
                                        ])
                                        
                                if data.get("sw_records"):
                                    for sw_rec in data["sw_records"]:
                                        all_school_work_rows.append([
                                            date_str, data["student_id"], data["name"], data["subject"], 
                                            sw_rec["text"], sw_rec["start"], sw_rec["end"], teacher_name
                                        ])

                                pending_updates.append(data)

                            rows_to_send = all_main_log_rows + all_continuous_next_rows
                            all_success = True
                            
                            if rows_to_send:
                                status.write("📝 全員のメイン記録（連続コマ分含む）を一括送信中...")
                                success = robust_api_call(save_logs_to_spreadsheet, rows_to_send, fallback_value=False)
                                if not success:
                                    all_success = False
                                    
                            if all_success and all_class_quiz_rows:
                                status.write("💯 全員の小テスト記録を一括送信中...")
                                success_q = robust_api_call(save_quizzes_to_dedicated_sheet, all_class_quiz_rows, fallback_value=False)
                                if not success_q:
                                    all_success = False
                                    
                            if all_success and all_school_work_rows:
                                status.write("🎒 学校ワークの進捗を送信中...")
                                success_sw = robust_api_call(save_school_work_progress_logs, all_school_work_rows, fallback_value=False)
                                if not success_sw:
                                    all_success = False

                            if all_success:
                                # 🌟 保存成功後にはじめてフラグ確定＆履行率更新を実行
                                for options_idx, abs_name, abs_att in absent_indices:
                                    st.session_state[f"saved_flag_{b}_{options_idx}"] = True
                                    st.session_state[f"saved_name_{b}_{options_idx}"] = abs_name
                                    st.session_state[f"saved_att_{b}_{options_idx}"] = abs_att
                                    st.session_state[f"saved_next_cont_{b}_{options_idx}"] = False

                                for data in pending_updates:
                                    options_idx = data["original_idx"]
                                    if "欠席" not in data["attendance"] and not data.get("is_trial"):
                                        try:
                                            robust_api_call(update_student_homework_rate, data["name"], data["subject"], data["assigned_p"], data["completed_p"])
                                        except Exception:
                                            pass
                                    st.session_state[f"saved_flag_{b}_{options_idx}"] = True
                                    st.session_state[f"saved_name_{b}_{options_idx}"] = data["name"]
                                    st.session_state[f"saved_att_{b}_{options_idx}"] = data.get("attendance", "")
                                    st.session_state[f"saved_next_cont_{b}_{options_idx}"] = data.get("is_next_continuous", False)

                                status.update(label="保存完了！", state="complete", expanded=False)
                                if all_continuous_next_rows:
                                    st.success(f"✅ コマ {b+1}（{actual_attendees}名）＋ 連続 {next_slot_short}（{len(all_continuous_next_rows)}名）の記録を保存しました！")
                                else:
                                    st.success(f"✅ コマ {b+1}（{actual_attendees}名）の記録を保存しました！")
                                st.session_state['last_saved_time'] = None 
                                all_save_triggered = (b, num_students)
                            else:
                                status.update(label="一部の保存に失敗しました", state="error", expanded=True)
                                st.error("🚨 通信エラーが発生しました。時間を置いてからやり直してください。")

            saved_count = sum(1 for idx in range(num_students) if st.session_state.get(f"saved_flag_{b}_{idx}", False))
            if saved_count == num_students and num_students > 0 and not all_save_triggered:
                st.success("🎉 このコマの全員の入力が完了しました！画面をリセットします...")
                all_save_triggered = (b, num_students)

    if all_save_triggered:
        b_idx, students_count = all_save_triggered
        for k in ["class_date", "sb_teacher", "class_type", "sb_class_slot"]:
            if f"{k}_{b_idx}" in st.session_state:
                del st.session_state[f"{k}_{b_idx}"]

        target_prefixes = [
            "sel_student", "new_name", "att", "late", "sub", "cont", "hw_forgot", 
            "done_start", "done_end", "texts", "new_usage_text", "adv_start", 
            "adv_end", "num_q", "q_name", "q_chap", "q_score", "w", 
            "conc", "reac", "hw_texts", "new_hw_text", "hw_ranges_num", 
            "n_s", "n_e", "advc", "p_msg", "next_h", "d_s", "d_e",
            "saved_flag", "saved_name", "saved_att", "saved_next_cont",
            "hw_reason", "hw_fix", "bring", "adv_unit", "hw_unit",
            "adv_ranges_num", "adv_s", "adv_e",
            "num_sw", "sw_text", "sw_s", "sw_e", "next_cont", "warn_ack",
            "adv_topic", "adv_tip", "adv_hw", "p_done", "p_plan"
        ]
        for i_idx in range(students_count):
            for key in list(st.session_state.keys()):
                for p in target_prefixes:
                    if key == f"{p}_{b_idx}_{i_idx}" or key.startswith(f"{p}_{b_idx}_{i_idx}_"):
                        del st.session_state[key]
                        break
        
        time.sleep(1.5)
        st.rerun()

    elif single_save_triggered:
        time.sleep(1.5)
        st.rerun()