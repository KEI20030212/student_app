# views/salary_dashboard.py

import streamlit as st
import pandas as pd
import math
import time
import zipfile
import io
import re
import unicodedata

from utils.api_guard import robust_api_call
from utils.g_sheets import (
    get_all_logs, 
    load_instructor_master, 
    update_instructor_master,
    publish_salary_data,
    load_system_settings
)
from utils.pdf_generator import generate_payslip_pdf

@st.cache_data(ttl=60, show_spinner="☁️ 授業データを一括取得中...（超高速🚀）")
def cached_get_all_logs():
    return robust_api_call(get_all_logs, fallback_value=pd.DataFrame())

def _parse_branches(sys_branch):
    """設定文字列から {プレフィックス: 校舎名} と校舎名リストを安全に構築する"""
    branch_dict = {}
    branches = []
    if sys_branch:
        for b in str(sys_branch).split(','):
            b = b.strip()
            if ':' in b:
                b_name, pref = b.split(':', 1)
                b_name = b_name.strip()
                pref = pref.strip().lower()
                if b_name and pref:
                    branch_dict[pref] = b_name
                    if b_name not in branches:
                        branches.append(b_name)
    if not branches:
        branches = ["その他"]
    return branch_dict, branches

@st.cache_data(ttl=3600, show_spinner="☁️ 講師マスタを読み込み中...")
def fetch_instructor_master_cached():
    df = robust_api_call(load_instructor_master, fallback_value=pd.DataFrame())
    settings = robust_api_call(load_system_settings, fallback_value={})
    _, branches = _parse_branches(settings.get("メイン校舎名", ""))
    
    default_cols = ["講師名", "1:1単価", "1:2単価", "1:3単価", "役職手当"]
    for b in branches:
        default_cols.append(f"交通費_{b}")

    if df.empty or "講師名" not in df.columns:
        return pd.DataFrame(columns=default_cols)
    
    for b in branches:
        trans_col = f"交通費_{b}"
        if trans_col not in df.columns:
            df[trans_col] = df.get("交通費", 0)
        
    return df

def _count_koma_by_type(df_teacher):
    """
    同じ「日付 × 授業コマ」ごとに出席生徒数と記録上の授業形態を集計し、
    連続コマ自動行と途中合流の生徒行が別々に保存されても正確に 1:1 / 1:2 / 1:3 を算出する。
    """
    koma_11 = 0
    koma_12 = 0
    koma_13 = 0

    df_work = df_teacher.copy()
    if '授業コマ' not in df_work.columns:
        df_work['授業コマ'] = ""
    else:
        df_work['授業コマ'] = df_work['授業コマ'].fillna("").astype(str)

    for (_, _), grp in df_work.groupby(['日付', '授業コマ'], dropna=False):
        if '出欠' in grp.columns:
            att_grp = grp[~grp['出欠'].astype(str).str.contains('欠席', na=False)]
        else:
            att_grp = grp

        if '生徒名' in att_grp.columns:
            s_col = att_grp['生徒名']
            if isinstance(s_col, pd.DataFrame):
                s_col = s_col.iloc[:, 0]
            attendee_count = int(s_col.nunique())
        else:
            attendee_count = len(att_grp)

        recorded_nums = []
        if '授業形態' in grp.columns:
            for val in grp['授業形態'].astype(str):
                m = re.search(r'1:(\d+)', val)
                if m:
                    recorded_nums.append(int(m.group(1)))
        recorded_max = max(recorded_nums) if recorded_nums else 0

        effective_n = min(3, max(attendee_count, recorded_max))
        if effective_n == 1:
            koma_11 += 1
        elif effective_n == 2:
            koma_12 += 1
        elif effective_n >= 3:
            koma_13 += 1

    return koma_11, koma_12, koma_13

def render_salary_dashboard_page():
    st.header("💰 給与・交通費ダッシュボード")

    df_instructors = fetch_instructor_master_cached().copy()

    if 'toast_msg' in st.session_state:
        st.toast(st.session_state['toast_msg'], icon="✨")
        del st.session_state['toast_msg']

    df_all_raw = cached_get_all_logs()
    df_all = df_all_raw.copy() if not df_all_raw.empty else pd.DataFrame()
    
    month_options = ["データなし"]
    
    if not df_all.empty and "APIエラー発生" not in df_all.columns and '日時' in df_all.columns:
        # 🌟 「名前」と「生徒名」の両方が存在しても列が重複しないように正規化
        if '名前' in df_all.columns and '生徒名' not in df_all.columns:
            df_all = df_all.rename(columns={'名前': '生徒名'})
        elif '名前' in df_all.columns and '生徒名' in df_all.columns:
            df_all['生徒名'] = df_all['生徒名'].replace('', pd.NA).fillna(df_all['名前'])
        
        df_all['日時'] = pd.to_datetime(df_all['日時'], format='mixed', errors='coerce')
        df_all = df_all.dropna(subset=['日時'])
        df_all['年月'] = df_all['日時'].dt.strftime("%Y年%m月")
        month_options = sorted(df_all['年月'].unique().tolist(), reverse=True)
    else:
        df_all = pd.DataFrame()

    col_month, col_btn = st.columns([2, 1], vertical_alignment="bottom")
    with col_month:
        selected_month = st.selectbox("📅 集計する月を選択", month_options)
    with col_btn:
        if st.button("🔄 給与データを最新に更新", type="primary", use_container_width=True):
            get_all_logs.clear()
            cached_get_all_logs.clear()
            fetch_instructor_master_cached.clear()
            st.toast("最新データを取得中...", icon="⏳")
            time.sleep(0.5)
            st.rerun()

    st.divider()

    tab_calc, tab_master = st.tabs(["📊 給与計算・明細発行", "👨‍🏫 講師単価・設定変更"])

    settings = robust_api_call(load_system_settings, fallback_value={})
    branch_dict, branches = _parse_branches(settings.get("メイン校舎名", ""))

    with tab_calc:
        if df_all.empty or selected_month == "データなし":
            st.info("集計対象のデータがありません。（右上の「🔄 給与データを最新に更新」をお試しください）")
        else:
            df_month = df_all[df_all['年月'] == selected_month].copy()
            
            if '生徒ID' not in df_month.columns:
                df_month['生徒ID'] = ""
                
            def get_branch(sid):
                sid = str(sid).strip().lower()
                if sid == "trial":
                    return "体験授業"
                for pref, b_name in branch_dict.items():
                    if sid.startswith(pref):
                        return b_name
                return "その他"
                
            df_month['校舎'] = df_month['生徒ID'].apply(get_branch)

            df_month['担当講師'] = df_month['担当講師'].astype(str)
            df_month_exploded = df_month.assign(担当講師=df_month['担当講師'].str.split(r'[\n,、]')).explode('担当講師')
            df_month_exploded['担当講師'] = df_month_exploded['担当講師'].str.strip()
            
            if '授業形態' in df_month_exploded.columns:
                df_month_exploded['授業形態'] = df_month_exploded['授業形態'].astype(str).apply(
                    lambda x: unicodedata.normalize('NFKC', x).replace(' ', '')
                )

            valid_teachers = [t for t in df_month_exploded['担当講師'].unique() if t not in ["未入力", "", "nan", "None"]]
            
            # 🌟 設定校舎に加え、「体験授業」「その他」にデータがあれば自動で集計対象に含める
            calc_branches = list(branches)
            for extra_b in ["体験授業", "その他"]:
                if (df_month_exploded['校舎'] == extra_b).any() and extra_b not in calc_branches:
                    calc_branches.append(extra_b)

            summary_list = []
            
            for branch in calc_branches:
                df_branch = df_month_exploded[df_month_exploded['校舎'] == branch].copy()
                
                for teacher in valid_teachers:
                    df_teacher = df_branch[df_branch['担当講師'] == teacher].copy()
                    if df_teacher.empty:
                        continue
                    
                    df_teacher['日付'] = df_teacher['日時'].dt.date

                    t_row_df = df_instructors[df_instructors["講師名"] == teacher]
                    if t_row_df.empty:
                        p11, p12, p13, trans, allowance = 1500, 1800, 2000, 0, 0
                    else:
                        t_row = t_row_df.iloc[0]
                        def safe_int(val, d=0):
                            try:
                                return int(float(val)) if not pd.isna(val) and val != "" else d
                            except Exception:
                                return d
                        p11 = safe_int(t_row.get('1:1単価', 1500), 1500)
                        p12 = safe_int(t_row.get('1:2単価', 1800), 1800)
                        p13 = safe_int(t_row.get('1:3単価', 2000), 2000)
                        
                        trans_key = f"交通費_{branch}"
                        trans = safe_int(t_row.get(trans_key, t_row.get('交通費', 0)), 0)
                        allowance = safe_int(t_row.get('役職手当', 0), 0)

                    koma_11, koma_12, koma_13 = _count_koma_by_type(df_teacher)

                    total_koma = koma_11 + koma_12 + koma_13
                    koma_salary = (koma_11 * p11) + (koma_12 * p12) + (koma_13 * p13)
                    
                    working_days = df_teacher['日付'].nunique()
                    transport_total = working_days * trans
                    final_salary = koma_salary + transport_total + allowance

                    summary_data = {
                        "🏫 校舎": branch, 
                        "👨‍🏫 担当講師": teacher, 
                        "合計コマ数": total_koma,
                        "1:1コマ": koma_11, 
                        "1:2コマ": koma_12, 
                        "1:3コマ": koma_13, 
                        "授業給 (円)": int(koma_salary),
                        "役職手当 (円)": int(allowance), 
                        "出勤日数": working_days, 
                        "交通費合計 (円)": int(transport_total), 
                        "💰 最終支給額 (円)": int(final_salary),
                        "単価_11": p11, "単価_12": p12, "単価_13": p13, 
                    }
                    
                    for b in branches:
                        t_key = f"交通費_{b}"
                        summary_data[f"単価_交_{b}"] = safe_int(t_row.get(t_key, 0)) if not t_row_df.empty else 0
                        
                    summary_list.append(summary_data)

            if summary_list:
                df_summary = pd.DataFrame(summary_list)
                st.subheader(f"📊 {selected_month} の給与一覧")
                
                b_tabs = st.tabs([f"🏫 {b}" for b in calc_branches] + ["🏢 全体データ(合算)"])
                
                display_cols = [c for c in df_summary.columns if not c.startswith("単価_")]
                
                for i, b in enumerate(calc_branches):
                    with b_tabs[i]:
                        df_b = df_summary[df_summary["🏫 校舎"] == b][display_cols]
                        st.dataframe(df_b, hide_index=True, use_container_width=True)
                        
                with b_tabs[-1]:
                    df_total_disp = df_summary.groupby("👨‍🏫 担当講師", as_index=False).agg({
                        "合計コマ数": "sum", "1:1コマ": "sum", "1:2コマ": "sum", "1:3コマ": "sum", 
                        "授業給 (円)": "sum", "出勤日数": "sum", "交通費合計 (円)": "sum", "💰 最終支給額 (円)": "sum"
                    })
                    
                    allowance_dict = df_instructors.set_index("講師名")["役職手当"].to_dict() if not df_instructors.empty else {}
                    def get_allowance(name):
                        try:
                            return int(float(allowance_dict.get(name, 0)))
                        except Exception:
                            return 0
                        
                    df_total_disp["役職手当 (円)"] = df_total_disp["👨‍🏫 担当講師"].apply(get_allowance)
                    df_total_disp["💰 最終支給額 (円)"] = df_total_disp["授業給 (円)"] + df_total_disp["交通費合計 (円)"] + df_total_disp["役職手当 (円)"]

                    cols_order = ["👨‍🏫 担当講師", "合計コマ数", "1:1コマ", "1:2コマ", "1:3コマ", "授業給 (円)", "役職手当 (円)", "出勤日数", "交通費合計 (円)", "💰 最終支給額 (円)"]
                    df_total_disp = df_total_disp[cols_order]
                    st.dataframe(df_total_disp, hide_index=True, use_container_width=True)

                c1, c2 = st.columns(2)
                with c1:
                    if st.button("📦 全員分の明細をZIP作成", use_container_width=True):
                        grouped_pdf_data = {}
                        
                        for row in summary_list:
                            t_name = row["👨‍🏫 担当講師"]
                            if t_name not in grouped_pdf_data:
                                pdf_data_init = {
                                    "講師名": t_name,
                                    "単価_11": row["単価_11"], "単価_12": row["単価_12"], "単価_13": row["単価_13"],
                                    "役職手当": row["役職手当 (円)"],
                                    "交通費合計": 0,
                                }
                                for b in branches:
                                    pdf_data_init[f"単価_交_{b}"] = row.get(f"単価_交_{b}", 0)
                                    pdf_data_init[b] = {"11": 0, "12": 0, "13": 0, "days": 0}
                                grouped_pdf_data[t_name] = pdf_data_init
                            
                            b_key = row["🏫 校舎"]
                            if b_key in grouped_pdf_data[t_name]:
                                grouped_pdf_data[t_name][b_key]["11"] += row["1:1コマ"]
                                grouped_pdf_data[t_name][b_key]["12"] += row["1:2コマ"]
                                grouped_pdf_data[t_name][b_key]["13"] += row["1:3コマ"]
                                grouped_pdf_data[t_name][b_key]["days"] += row["出勤日数"]
                            
                            grouped_pdf_data[t_name]["交通費合計"] += row["交通費合計 (円)"]

                        zip_buffer = io.BytesIO()
                        with zipfile.ZipFile(zip_buffer, "w", zipfile.ZIP_DEFLATED) as zip_file:
                            for pdf_dict in grouped_pdf_data.values():
                                pdf_bytes = generate_payslip_pdf(pdf_dict, selected_month)
                                zip_file.writestr(f"給与明細_{selected_month}_{pdf_dict['講師名']}.pdf", pdf_bytes)
                                
                        st.download_button("📥 ZIPをダウンロード", zip_buffer.getvalue(), f"{selected_month}_給与明細.zip", "application/zip", type="primary", use_container_width=True)
                
                with c2:
                    if st.button(f"🚀 {selected_month} の給与を公開する", use_container_width=True):
                        with st.spinner("送信中..."):
                            success = robust_api_call(publish_salary_data, selected_month, df_summary[display_cols], fallback_value=False)
                            if success:
                                st.success("✅ 公開しました！")
                            else:
                                st.error("⚠️ 送信に失敗しました。")
            else:
                st.warning(
                    f"⚠️ {selected_month} の集計対象データが見つかりませんでした。\n\n"
                    f"・対象月のログ件数: **{len(df_month)}件**\n"
                    f"・有効な担当講師: **{len(valid_teachers)}名**\n"
                    f"・設定されている校舎: **{branches}**\n"
                    f"・ログから判定された校舎: **{df_month['校舎'].unique().tolist()}**"
                )

    with tab_master:
        st.subheader("⚙️ 講師マスタの設定変更")
        
        target_teacher = st.selectbox("設定を変更する講師を選択してください", ["選択してください"] + df_instructors["講師名"].tolist())
        
        if target_teacher != "選択してください":
            current_vals = df_instructors[df_instructors["講師名"] == target_teacher].iloc[0]
            
            with st.form("individual_edit_form"):
                col1, col2 = st.columns(2)
                with col1:
                    new_11 = st.number_input("1:1 単価", value=int(current_vals.get('1:1単価', 1500)), step=100)
                    new_12 = st.number_input("1:2 単価", value=int(current_vals.get('1:2単価', 1800)), step=100)
                    new_13 = st.number_input("1:3 単価", value=int(current_vals.get('1:3単価', 2000)), step=100)
                with col2:
                    new_trans = {}
                    for b in branches:
                        trans_key = f"交通費_{b}"
                        new_val = st.number_input(f"{b} 交通費/日", value=int(current_vals.get(trans_key, 0)), step=10)
                        new_trans[trans_key] = new_val
                    new_allowance = st.number_input("役職手当", value=int(current_vals.get('役職手当', 0)), step=1000)
                
                if st.form_submit_button("✅ この内容で保存する", type="primary"):
                    idx = df_instructors.index[df_instructors["講師名"] == target_teacher][0]
                    df_instructors.at[idx, '1:1単価'] = new_11
                    df_instructors.at[idx, '1:2単価'] = new_12
                    df_instructors.at[idx, '1:3単価'] = new_13
                    
                    for k, v in new_trans.items():
                        df_instructors.at[idx, k] = v
                        
                    df_instructors.at[idx, '役職手当'] = new_allowance
                    
                    with st.spinner("☁️ 保存中..."):
                        if robust_api_call(update_instructor_master, df_instructors, fallback_value=False):
                            fetch_instructor_master_cached.clear()
                            st.session_state['toast_msg'] = f"✅ {target_teacher} 先生の給料・手当設定を更新しました！"
                            st.rerun()
        
        st.divider()
        st.markdown("##### 📋 講師設定一覧（確認用）")
        st.dataframe(df_instructors, hide_index=True, use_container_width=True)