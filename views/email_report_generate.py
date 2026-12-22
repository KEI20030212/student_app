# views/email_report_generate.py

import streamlit as st
import datetime
import re
import pandas as pd
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart

from utils.g_sheets import (
    get_all_logs,
    load_quiz_records, 
    get_sent_list,      
    update_sent_flag,
    get_student_master,
    get_quiz_master_dict,
    load_system_settings
)
from utils.g_drive import (
    get_all_student_folders_map,
    resolve_student_folder_id,
    get_daily_uploaded_files_by_folder,
    fetch_thumbnails_batch,
    delete_file_from_drive,
    clear_daily_drive_cache
)
from utils.api_guard import robust_api_call
from utils.report_guard import (
    REPORT_HEADING_ADVICE,
    REPORT_HEADING_PARENT,
    REPORT_HEADING_TRIAL_ADVICE,
    REPORT_HEADING_TRIAL_PARENT,
    format_concentration_for_parent,
    format_reaction_for_parent,
    format_hw_reason_for_parent,
    format_hw_fix_for_parent,
    get_parent_care_note,
)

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

def cached_get_student_master():
    df = robust_api_call(get_student_master, fallback_value=pd.DataFrame())
    return df.copy() if not df.empty else df

def cached_get_quiz_master():
    return robust_api_call(get_quiz_master_dict, fallback_value={})

# --- 連続コマ整形ヘルパー ---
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

# --- 答案写真照合・サムネイル描画ヘルパー ---
def _format_jst_time(iso_str):
    """DriveのUTC ISO時刻を日本時間 HH:MM 表記へ変換する"""
    try:
        dt = pd.to_datetime(iso_str, utc=True).tz_convert('Asia/Tokyo')
        return dt.strftime('%H:%M')
    except Exception:
        return ""

def _normalize_name(name):
    """全角・半角スペースを除去して氏名比較用文字列を作る"""
    return re.sub(r'[\s\u3000]+', '', str(name).strip())

def _find_folder_by_student_name(student_name, folder_map):
    """授業ログがない生徒（自習のみ）のため、キャッシュ済みフォルダ一覧から生徒名でフォルダIDとIDを逆引きする"""
    target_norm = _normalize_name(student_name)
    if not target_norm:
        return None, "自習"
    by_name = folder_map.get("by_name", {})
    for fname, fid in by_name.items():
        if "_" in fname:
            sid_part, name_part = fname.split("_", 1)
            if _normalize_name(name_part) == target_norm:
                return fid, sid_part.strip()
        elif _normalize_name(fname) == target_norm:
            return fid, "自習"
    return None, "自習"

def _get_quiz_mode_label(row):
    """小テスト行から「実施形態」列の値（自習・1コマ目など）を取得する"""
    for col in ['実施形態', '実施タイミング', '実施コマ']:
        if col in row.index:
            val = str(row.get(col, '')).strip()
            if val and val.lower() != 'nan':
                return val
    return ""

def _format_quiz_summary_list(student_quizzes, quiz_master):
    """小テスト記録のDataFrameから「【テキスト 単元】 点数/満点（実施形態）」のリストを生成する"""
    results = []
    if student_quizzes.empty:
        return results
    for _, row in student_quizzes.iterrows():
        t_name = str(row.get('テキスト', '不明')).strip()
        chap_raw = row.get('単元', '不明')
        score = row.get('点数', '不明')
        mode_str = _get_quiz_mode_label(row)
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
        mode_tag = f"（{mode_str}）" if "自習" in mode_str else ""
        results.append(f"【{t_name} {chap}】 {score}/{full_marks}点{mode_tag}")
    return results

def _render_photo_card(f_info, thumb_map, key_prefix):
    """サムネイル1枚＋時刻・Driveリンク・gomi移動ボタンを描画する"""
    fid = f_info.get("id", "")
    fname = f_info.get("name", "無題")
    furl = f_info.get("webViewLink", "")
    ftime = _format_jst_time(f_info.get("createdTime", ""))

    if fid in thumb_map:
        st.image(thumb_map[fid], use_container_width=True)
    else:
        st.info("📄 サムネイル生成中（数秒後に再チェックしてください）")

    caption_text = f"{ftime} / {fname}" if ftime else fname
    st.caption(caption_text)

    c_link, c_del = st.columns([1.2, 1])
    with c_link:
        if furl:
            st.link_button("🔗 拡大", furl, use_container_width=True)
    with c_del:
        with st.popover("🗑️ 削除", use_container_width=True):
            st.warning(f"「{fname}」を gomi フォルダへ移動しますか？")
            if st.button("移動を実行する", key=f"email_del_drv_{key_prefix}_{fid}", type="primary", use_container_width=True):
                if robust_api_call(delete_file_from_drive, fid, fallback_value=False):
                    st.toast("🗑️ gomiフォルダへ移動しました", icon="✅")
                    clear_daily_drive_cache()
                    st.rerun()
                else:
                    st.error("移動に失敗しました。")

# --- 📧 メール送信のコア機能 ---
def send_email_report(to_email, subject, body_text):
    """ システムから保護者へ直接メールを送信する関数 """
    sender_email = st.secrets.get("EMAIL_SENDER", "")
    sender_password = st.secrets.get("EMAIL_PASSWORD", "")
    
    if not sender_email or not sender_password:
        return False, "⚠️ StreamlitのSecretsにメール設定 (EMAIL_SENDER, EMAIL_PASSWORD) がありません。"
    
    if not to_email or "@" not in to_email:
        return False, "⚠️ 送信先のメールアドレスが正しくありません。"

    try:
        msg = MIMEMultipart()
        msg['From'] = sender_email
        msg['To'] = to_email
        msg['Subject'] = subject
        msg.attach(MIMEText(body_text, 'plain', 'utf-8'))

        server = smtplib.SMTP('smtp.gmail.com', 587)
        server.starttls()
        server.login(sender_email, sender_password)
        server.send_message(msg)
        server.quit()
        return True, "送信成功"
    except Exception as e:
        return False, f"送信エラー: {str(e)}"

# --- メイン描画関数 ---
def render_email_report_tab(can_use_report):
    st.write("授業日を選択し、内容を確認して**「送信ボタン」**を押すだけで、保護者へ直接メールを送ります✨")
    
    selected_date = st.date_input("📅 授業日を選択", datetime.date.today(), key="email_target_date")
    date_str = selected_date.strftime("%Y/%m/%d")

    st.divider()

    with st.spinner(f"{date_str} の全データとDrive答案を解析中..."):
        df_all_logs = cached_get_all_logs()
        df_all_quizzes = cached_load_quiz_records()
        df_students = cached_get_student_master()
        quiz_master = cached_get_quiz_master()

        if df_all_logs.empty or "APIエラー発生" in df_all_logs.columns:
            st.error("授業記録データの取得に失敗しました。")
            st.stop()

        df_all_logs['日時'] = pd.to_datetime(df_all_logs['日時'], format='mixed', errors='coerce')
        target_date = pd.to_datetime(selected_date).date()
        daily_logs_raw = df_all_logs[df_all_logs['日時'].dt.date == target_date]
        daily_logs, cont_logs = _split_continuous_skip_logs(daily_logs_raw)

        if not df_all_quizzes.empty and "APIエラー発生" not in df_all_quizzes.columns and '日時' in df_all_quizzes.columns:
            df_all_quizzes['日時'] = pd.to_datetime(df_all_quizzes['日時'], format='mixed', errors='coerce')
            daily_quizzes = df_all_quizzes[df_all_quizzes['日時'].dt.date == target_date]
        else:
            daily_quizzes = pd.DataFrame()

        # 🌟 Drive全生徒フォルダ＆当日ファイルを一括取得（APIコール最大2回で超軽量）
        folder_map = robust_api_call(get_all_student_folders_map, fallback_value={"by_name": {}, "by_id": {}})
        daily_files_by_folder = robust_api_call(get_daily_uploaded_files_by_folder, date_str, fallback_value={})

    if daily_logs.empty and daily_quizzes.empty and not daily_files_by_folder:
        st.info(f"📅 {date_str} の授業記録・小テスト記録はまだありません。")
        return

    id_col = '生徒ID' if (not daily_logs.empty and '生徒ID' in daily_logs.columns) else None
    name_col = '名前' if (not daily_logs.empty and '名前' in daily_logs.columns) else '生徒名'

    target_students = (
        daily_logs[[id_col, name_col]].drop_duplicates().to_dict('records')
        if not daily_logs.empty else []
    )

    # ==========================================================
    # 📸 当日答案写真の自動照合（授業実施＋授業外の自習実施＋誤保存）
    # ==========================================================
    audit_map = {}          # student_id(str) -> audit dict（授業あり生徒）
    extra_quiz_audits = []  # 授業ログなし＋小テスト記録あり（自習等）の生徒
    expected_folder_ids = set()
    lesson_student_names_norm = set()

    missing_photo_items = []
    excess_photo_items = []
    no_quiz_students = []
    ok_count = 0
    self_study_ok_count = 0

    # 1. 本日授業がある生徒を照合
    for s in target_students:
        s_name = str(s.get(name_col, "不明")).strip()
        s_id = str(s.get(id_col, "未設定")).strip()
        lesson_student_names_norm.add(_normalize_name(s_name))

        student_classes_today = daily_logs[daily_logs[id_col].astype(str) == s_id]
        used_myetore = any("Myeトレ" in str(row.get("テキスト", "")) for _, row in student_classes_today.iterrows())

        if not daily_quizzes.empty and '名前' in daily_quizzes.columns:
            student_quizzes = daily_quizzes[daily_quizzes['名前'].apply(_normalize_name) == _normalize_name(s_name)]
        else:
            student_quizzes = pd.DataFrame()

        quiz_count = len(student_quizzes)
        quiz_summary = _format_quiz_summary_list(student_quizzes, quiz_master)

        folder_id = resolve_student_folder_id(s_id, s_name, folder_map)
        if folder_id:
            expected_folder_ids.add(folder_id)
        drive_files = daily_files_by_folder.get(folder_id, []) if folder_id else []
        drive_count = len(drive_files)

        if quiz_count > drive_count:
            status = "missing"
            missing_photo_items.append(f"{s_name}（記録{quiz_count}件 / 写真{drive_count}枚）")
        elif drive_count > quiz_count:
            status = "excess"
            excess_photo_items.append(f"{s_name}（記録{quiz_count}件 / 写真{drive_count}枚）")
        elif quiz_count > 0:
            status = "ok"
            ok_count += 1
        elif used_myetore:
            status = "myetore"
        else:
            status = "no_quiz"
            no_quiz_students.append(s_name)

        audit_map[s_id] = {
            "student_id": s_id,
            "student_name": s_name,
            "folder_id": folder_id,
            "quiz_count": quiz_count,
            "quiz_summary": quiz_summary,
            "drive_files": drive_files,
            "drive_count": drive_count,
            "used_myetore": used_myetore,
            "is_self_study_only": False,
            "mode_label": "授業",
            "status": status
        }

    # 2. 本日授業ログはないが、小テスト記録がある生徒（実施形態＝自習など）を照合
    if not daily_quizzes.empty and '名前' in daily_quizzes.columns:
        seen_extra_norms = set()
        for raw_q_name in daily_quizzes['名前'].dropna().unique():
            q_name = str(raw_q_name).strip()
            q_norm = _normalize_name(q_name)
            if not q_norm or q_norm in lesson_student_names_norm or q_norm in seen_extra_norms:
                continue
            seen_extra_norms.add(q_norm)

            student_quizzes = daily_quizzes[daily_quizzes['名前'].apply(_normalize_name) == q_norm]
            quiz_count = len(student_quizzes)
            quiz_summary = _format_quiz_summary_list(student_quizzes, quiz_master)

            modes = [_get_quiz_mode_label(r) for _, r in student_quizzes.iterrows()]
            is_self_study = any("自習" in m for m in modes)
            mode_label = "自習" if is_self_study else (modes[0] if modes and modes[0] else "授業外小テスト")

            folder_id, resolved_sid = _find_folder_by_student_name(q_name, folder_map)
            if folder_id:
                expected_folder_ids.add(folder_id)
            drive_files = daily_files_by_folder.get(folder_id, []) if folder_id else []
            drive_count = len(drive_files)

            if quiz_count > drive_count:
                status = "missing"
                missing_photo_items.append(f"{q_name}（{mode_label}：記録{quiz_count}件 / 写真{drive_count}枚）")
            elif drive_count > quiz_count:
                status = "excess"
                excess_photo_items.append(f"{q_name}（{mode_label}：記録{quiz_count}件 / 写真{drive_count}枚）")
            else:
                status = "ok"
                self_study_ok_count += 1

            extra_quiz_audits.append({
                "student_id": resolved_sid,
                "student_name": q_name,
                "folder_id": folder_id,
                "quiz_count": quiz_count,
                "quiz_summary": quiz_summary,
                "drive_files": drive_files,
                "drive_count": drive_count,
                "used_myetore": False,
                "is_self_study_only": True,
                "mode_label": mode_label,
                "status": status
            })

    # 3. 本日授業ログも小テスト記録（自習含む）もないフォルダへの保存だけを「誤保存疑い」として検知
    stray_uploads = []
    for fid, flist in daily_files_by_folder.items():
        if fid not in expected_folder_ids and flist:
            stray_uploads.append({
                "folder_id": fid,
                "folder_name": folder_map.get("by_id", {}).get(fid, fid),
                "files": flist
            })

    if can_use_report:
        with st.container(border=True):
            h_col, btn_col = st.columns([3.5, 1], vertical_alignment="center")
            with h_col:
                st.markdown("#### 📸 本日の答案写真 自動照合 ＆ 一括チェック")
            with btn_col:
                if st.button("🔄 写真だけ再チェック", key="email_refresh_drive_audit", use_container_width=True):
                    clear_daily_drive_cache()
                    st.rerun()

            has_critical = bool(stray_uploads or missing_photo_items or excess_photo_items)

            if stray_uploads:
                stray_labels = [f"{x['folder_name']}（{len(x['files'])}枚）" for x in stray_uploads]
                st.error(
                    f"🚨 **【重大・取り違え／点数入力漏れ疑い】本日の授業記録も小テスト記録（自習含む）もない生徒のフォルダに写真が保存されています！**\n\n"
                    f"**{'、'.join(stray_labels)}**"
                )
            if missing_photo_items:
                st.error(
                    f"🚨 **【写真 保存漏れ】小テスト記録に対してDriveの写真が足りません（{len(missing_photo_items)}名）**\n\n"
                    f"**{'、'.join(missing_photo_items)}**"
                )
            if excess_photo_items:
                st.warning(
                    f"⚠️ **【枚数超過・誤混入／入力漏れ疑い】小テスト記録より写真が多い生徒がいます（{len(excess_photo_items)}名）**\n\n"
                    f"**{'、'.join(excess_photo_items)}**\n\n"
                    "※ 小テストが**両面（表裏2枚）**で撮影されている場合は枚数が多く表示されます。下のサムネイルで同一生徒の表裏かだけご確認ください。"
                )
            if not has_critical:
                total_ok = ok_count + self_study_ok_count
                if total_ok > 0:
                    detail_parts = []
                    if ok_count > 0:
                        detail_parts.append(f"授業：{ok_count}名")
                    if self_study_ok_count > 0:
                        detail_parts.append(f"自習等：{self_study_ok_count}名")
                    st.success(f"✅ 本日の小テスト答案は全員分そろっています（枚数一致：{' / '.join(detail_parts)} ／ 誤保存なし）。下のサムネイルで氏名の最終確認を行ってください。")
                else:
                    st.info("ℹ️ 本日の小テスト実施・写真アップロードはまだありません。")

            if no_quiz_students:
                st.caption(f"💡 授業あり・小テスト記録なし（答案確認URL未添付）：{', '.join(no_quiz_students)}")

            # 🌟 サムネイル一括確認エリア（授業＋自習＋誤保存すべてを1回で並列取得）
            all_audits = list(audit_map.values()) + extra_quiz_audits
            all_files_for_thumb = []
            for st_item in stray_uploads:
                for f in st_item["files"]:
                    all_files_for_thumb.append((f["id"], f.get("thumbnailLink", "")))
            for aud in all_audits:
                for f in aud["drive_files"]:
                    all_files_for_thumb.append((f["id"], f.get("thumbnailLink", "")))

            total_uploaded_photos = len(all_files_for_thumb)
            if total_uploaded_photos > 0:
                with st.expander(
                    f"🖼️ 本日の答案サムネイル一括確認（全{total_uploaded_photos}枚・クリックで開閉）",
                    expanded=True
                ):
                    thumb_map = fetch_thumbnails_batch(tuple(all_files_for_thumb), size=500)

                    # 1. 記録なしフォルダへの保存を最上部に表示
                    for st_idx, st_item in enumerate(stray_uploads):
                        st.markdown(f"##### 🚨 記録なしフォルダへの保存（取り違え・入力漏れ疑い）：`{st_item['folder_name']}` （{len(st_item['files'])}枚）")
                        cols = st.columns(min(4, max(1, len(st_item['files']))))
                        for f_idx, f_info in enumerate(st_item['files']):
                            with cols[f_idx % len(cols)]:
                                _render_photo_card(f_info, thumb_map, f"stray_{st_idx}_{f_idx}")
                        st.divider()

                    # 2. 当日生徒（授業＆自習）を「異常あり（超過→漏れ）→ 正常（授業→自習）」順で一覧表示
                    priority_order = {"excess": 0, "missing": 1, "ok": 2, "myetore": 3, "no_quiz": 4}
                    students_with_photos = [a for a in all_audits if a["drive_count"] > 0]
                    students_with_photos.sort(
                        key=lambda x: (priority_order.get(x["status"], 9), 1 if x["is_self_study_only"] else 0, x["student_name"])
                    )

                    for a_idx, aud in enumerate(students_with_photos):
                        if aud["status"] == "excess":
                            badge = f"⚠️ 枚数超過（記録{aud['quiz_count']}件 / 写真{aud['drive_count']}枚 ※両面撮影ならOK）"
                        elif aud["status"] == "missing":
                            badge = f"🚨 写真不足（記録{aud['quiz_count']}件 / 写真{aud['drive_count']}枚）"
                        else:
                            badge = f"✅ 一致（{aud['drive_count']}/{aud['quiz_count']}枚）"

                        mode_badge = f" ［📚 {aud['mode_label']}のみ］" if aud["is_self_study_only"] else ""
                        quiz_line = " ／ ".join(aud["quiz_summary"]) if aud["quiz_summary"] else "小テスト記録なし"
                        st.markdown(f"**👤 {aud['student_name']}（ID: {aud['student_id']}）**{mode_badge} {badge}  \n📝 {quiz_line}")

                        flist = aud["drive_files"]
                        cols = st.columns(min(4, max(1, len(flist))))
                        for f_idx, f_info in enumerate(flist):
                            with cols[f_idx % len(cols)]:
                                _render_photo_card(f_info, thumb_map, f"stu_{a_idx}_{f_idx}")
                        if a_idx < len(students_with_photos) - 1:
                            st.divider()

    if daily_logs.empty:
        st.info(f"📅 {date_str} の授業記録はまだありません（自習等の小テスト確認のみ表示しています）。")
        return

    sent_id_list = robust_api_call(get_sent_list, date_str, fallback_value=[])

    # ==========================================================
    # 🏫 校舎別 メールレポート生成エリア
    # ==========================================================
    settings = robust_api_call(load_system_settings, fallback_value={})
    sys_branch = settings.get("メイン校舎名", "")
    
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
                student_id = str(student_info.get(id_col, "未設定")).strip()
                student_name = str(student_info.get(name_col, "不明")).strip()
                aud = audit_map.get(student_id, {})
                care_note = get_parent_care_note(df_students, student_id=student_id, student_name=student_name)

                parent_email = ""
                if not df_students.empty and '生徒ID' in df_students.columns:
                    target_row = df_students[df_students['生徒ID'].astype(str).str.strip() == student_id]
                    if not target_row.empty and '保護者メールアドレス' in target_row.columns:
                        email_val = target_row.iloc[0]['保護者メールアドレス']
                        if pd.notna(email_val) and str(email_val).strip() != "":
                            parent_email = str(email_val).strip()

                student_classes = daily_logs[daily_logs[id_col].astype(str) == student_id]
                student_cont_logs = cont_logs[cont_logs[id_col].astype(str) == student_id] if not cont_logs.empty else pd.DataFrame()
                class_sections = []
                advice_sections = []
                hw_sections = []
                parent_msg_sections = []
                bring_sections = []
                is_myetore_used = False 

                for _, row in student_classes.iterrows():
                    teacher = row.get("担当講師", "（未入力）")
                    subject = row.get("科目", "（未入力）")
                    period = _resolve_display_period(row, student_cont_logs)
                    
                    text_name = str(row.get("テキスト", "")).strip()
                    if text_name == "nan":
                        text_name = ""
                    end_page = str(row.get("終了ページ", "")).strip()
                    if end_page == "nan":
                        end_page = ""
                    
                    if "Myeトレ" in text_name:
                        is_myetore_used = True
                    
                    if end_page:
                        progress = "\n " + end_page.replace("\n", "\n ") if "\n" in end_page else end_page
                    elif text_name:
                        progress = f"{text_name}"
                    else:
                        progress = "（未入力）"
                    
                    # 🛡️ プルダウン4項目を保護者向け表現へ自動変換（シートの集計値はそのまま）
                    concentration = format_concentration_for_parent(row.get("集中力", ""))
                    reaction = format_reaction_for_parent(row.get("ミスへの反応", ""))
                    if concentration or reaction:
                        conc_disp = concentration if concentration else "（未入力）"
                        reac_disp = reaction if reaction else "（未入力）"
                        attitude = f"集中力: {conc_disp} / ミスへの反応: {reac_disp}"
                    else:
                        attitude = "（未入力）"

                    hw_reason = format_hw_reason_for_parent(row.get("未達成の理由", ""))
                    hw_fix = format_hw_fix_for_parent(row.get("本日の修正策", ""))
                    if hw_reason and hw_fix:
                        hw_status_line = f"\n・宿題状況：未達成（理由: {hw_reason} ➡ 対策: {hw_fix}）"
                    elif hw_reason:
                        hw_status_line = f"\n・宿題状況：未達成（理由: {hw_reason}）"
                    elif hw_fix:
                        hw_status_line = f"\n・宿題状況：未達成（対策: {hw_fix}）"
                    else:
                        hw_status_line = ""
                    
                    advice = str(row.get("授業アドバイス", row.get("アドバイス", ""))).strip()
                    parent_msg = str(row.get("保護者への連絡", "")).strip()
                    
                    bring = str(row.get("次回の持ち物", "")).strip()
                    if bring and bring != "nan":
                        bring_sections.append(f"・{bring}（{subject}）")
                    
                    next_hw_pages = str(row.get("次回の宿題ページ数", "")).strip()
                    if next_hw_pages in ("nan", "-"):
                        next_hw_pages = ""
                    hw_content = f"{next_hw_pages}" if next_hw_pages else ""

                    prefix = "🎨 【体験内容】" if bucket_name == "体験授業" else "📅 【授業内容】"
                    class_text = f"{prefix}（{period} / {subject} / 担当：{teacher}）\n・進捗：{progress}\n・様子：{attitude}{hw_status_line}"
                    class_sections.append(class_text)

                    author_label = f"{teacher}先生より" if bucket_name == "体験授業" else f"{subject} {teacher}先生より"
                    if advice and advice not in ("nan", "", "-"):
                        advice_sections.append(f"《{author_label}》\n{advice}")
                    if parent_msg and parent_msg not in ("nan", "", "-"):
                        parent_msg_sections.append(f"《{author_label}》\n{parent_msg}")
                    if hw_content:
                        hw_sections.append(f"《{author_label}》\n{hw_content}")

                classes_text = "\n\n".join(class_sections)
                bring_text = "🎒 【次回の持ち物】\n" + "\n".join(bring_sections) + "\n\n" if bring_sections else ""
                hw_text = "📘 【次回の宿題】\n" + "\n\n".join(hw_sections) + "\n\n" if hw_sections else ""

                quiz_text = "小テストは実施していません"
                drive_url_line = ""
                quiz_results_list = []
                
                if not daily_quizzes.empty and '名前' in daily_quizzes.columns:
                    student_quizzes = daily_quizzes[daily_quizzes['名前'].apply(_normalize_name) == _normalize_name(student_name)]
                    if not student_quizzes.empty:
                        quiz_results_list = [f"【{row.get('テキスト', '不明')} {row.get('単元', '不明')}】: {row.get('点数', '不明')}点" for _, row in student_quizzes.iterrows()]
                        # 🌟 キャッシュ済みフォルダIDを利用（個別API呼び出し不要で高速）
                        folder_id = aud.get("folder_id")
                        if folder_id:
                            drive_url_line = f"📂 【本日の答案確認URL】\nhttps://drive.google.com/drive/folders/{folder_id}\n\n"

                if is_myetore_used:
                    quiz_results_list.append("Myeトレの該当範囲をご確認ください")
                if quiz_results_list:
                    quiz_text = "\n・".join(quiz_results_list)

                email_subject = f"【授業報告】{date_str} {student_name} 様の学習レポート"
                
                if bucket_name == "体験授業":
                    advices_block = f"{REPORT_HEADING_TRIAL_ADVICE}\n" + "\n\n".join(advice_sections) + "\n\n" if advice_sections else ""
                    msgs_block = f"{REPORT_HEADING_TRIAL_PARENT}\n" + "\n\n".join(parent_msg_sections) + "\n\n" if parent_msg_sections else ""
                    email_message = (
                        f"保護者様\n\n本日は {student_name} さんの「体験授業」にお越しいただき、ありがとうございました！\n\n"
                        f"{classes_text}\n\n💯 【小テスト結果】\n・{quiz_text}\n\n"
                        f"{drive_url_line}{bring_text}{advices_block}{msgs_block}引き続きよろしくお願いいたします。\n（システム自動送信）"
                    )
                else:
                    advices_block = f"{REPORT_HEADING_ADVICE}\n" + "\n\n".join(advice_sections) + "\n\n" if advice_sections else ""
                    msgs_block = f"{REPORT_HEADING_PARENT}\n" + "\n\n".join(parent_msg_sections) + "\n\n" if parent_msg_sections else ""
                    email_message = (
                        f"保護者様\n\nお世話になっております。本日の {student_name} さんの授業報告です。\n\n"
                        f"{classes_text}\n\n💯 【小テスト結果】\n・{quiz_text}\n\n"
                        f"{drive_url_line}{bring_text}{hw_text}{advices_block}{msgs_block}よろしくお願いいたします。\n（システム自動送信）"
                    )

                checkbox_key = f"email_sent_{date_str}_{student_id}"
                is_already_sent = student_id in sent_id_list
                
                c_check, c_exp = st.columns([1, 9])
                check_val = c_check.checkbox("送済", value=is_already_sent, key=checkbox_key, disabled=True)

                st_status = aud.get("status", "")
                if st_status == "missing":
                    photo_badge = f" ［🚨 写真不足 {aud.get('drive_count', 0)}/{aud.get('quiz_count', 0)}］"
                elif st_status == "excess":
                    photo_badge = f" ［⚠️ 写真超過 {aud.get('drive_count', 0)}/{aud.get('quiz_count', 0)}］"
                elif st_status == "ok":
                    photo_badge = f" ［📸 {aud.get('drive_count', 0)}/{aud.get('quiz_count', 0)} OK］"
                else:
                    photo_badge = ""
                
                care_badge = " ［🚨 配慮メモ］" if care_note else ""
                label_suffix = " ［✅ 送信完了］" if check_val else ""

                with c_exp:
                    with st.expander(f"👤 {student_name}{photo_badge}{care_badge}{label_suffix}", expanded=not check_val):
                        if care_note:
                            st.error(f"🚨 **【保護者配慮メモ（送信前確認・非公開）】**\n\n{care_note}")

                        if st_status == "missing":
                            st.warning("⚠️ 小テストの答案写真が不足しています。Driveへ保存してから送信することをおすすめします。")

                        addr_key = f"email_addr_{date_str}_{student_id}"
                        body_key = f"email_body_{date_str}_{student_id}"
                        btn_key = f"email_btn_send_{date_str}_{student_id}"

                        col_mail, col_btn = st.columns([3, 1])
                        with col_mail:
                            target_email = st.text_input("✉️ 送信先メールアドレス", value=parent_email, key=addr_key)
                            
                        st.text_area("📝 メールのプレビュー（ここで手直し可能）", value=email_message, height=300, key=body_key)
                        
                        if st.button("📧 この内容でメールを送信する", key=btn_key, type="primary"):
                            if can_use_report:
                                with st.spinner("メールを送信中..."):
                                    final_body = st.session_state[body_key]
                                    success, msg = send_email_report(target_email, email_subject, final_body)
                                    
                                if success:
                                    st.success(f"✅ {student_name} さんの保護者へメールを送信しました！")
                                    robust_api_call(update_sent_flag, date_str, student_id, True)
                                    st.rerun()
                                else:
                                    st.error(msg)
                            else:
                                st.error("送信権限がありません。")