import streamlit as st
from datetime import datetime, timedelta, timezone
import json
import gspread
from google.oauth2.service_account import Credentials
import pandas as pd
import re
import math
import time
import streamlit.components.v1 as components
import base64
import altair as alt
import pickle
import threading
import random
import zlib


def get_jst_now():
    """現在時刻を日本時間(JST)で取得する"""
    jst = timezone(timedelta(hours=9), 'JST')
    return datetime.now(jst).strftime('%Y-%m-%d %H:%M:%S')


# --------------------------------------------------
# ⚙️ 設定（接続・ワークシートのキャッシュ統一）
# --------------------------------------------------
SPREADSHEET_ID = '1tnhK-rvf_cSXmuY9REkD_cK6Wg4XP7alc1UHTpSRrv4'


@st.cache_resource
def get_gc_client():
    scopes = ['https://www.googleapis.com/auth/spreadsheets', 'https://www.googleapis.com/auth/drive']
    secret_dict = json.loads(st.secrets["gcp_service_account_json"])
    credentials = Credentials.from_service_account_info(secret_dict, scopes=scopes)
    return gspread.authorize(credentials)


@st.cache_resource(ttl=3600)
def get_spreadsheet(sheet_id=SPREADSHEET_ID):
    """スプレッドシート接続を1時間キャッシュ（別シートIDにも対応）"""
    gc = get_gc_client()
    return gc.open_by_key(sheet_id)


@st.cache_resource(ttl=3600)
def get_worksheet(sheet_name, sheet_id=SPREADSHEET_ID):
    """ワークシートオブジェクトを1時間キャッシュ（Read消費ゼロ）"""
    sh = get_spreadsheet(sheet_id)
    return sh.worksheet(sheet_name)


def _get_or_create_worksheet(sheet_name, rows=100, cols=10, sheet_id=SPREADSHEET_ID):
    """シート取得。無ければ作成してキャッシュを更新する"""
    try:
        return get_worksheet(sheet_name, sheet_id)
    except gspread.exceptions.WorksheetNotFound:
        sh = get_spreadsheet(sheet_id)
        ws = sh.add_worksheet(title=sheet_name, rows=str(rows), cols=str(cols))
        get_worksheet.clear()
        return ws


# --------------------------------------------------
# 汎用
# --------------------------------------------------
@st.cache_data(ttl=600)
def get_all_logs():
    ws = get_worksheet("授業ログ統合")
    data = ws.get_all_records()
    return pd.DataFrame(data)


def get_student_logs(student_name):
    df = get_all_logs()
    if df.empty:
        return df
    return df[df["名前"] == student_name]


def ensure_global_sheets(sh):
    titles = [ws.title for ws in sh.worksheets()]
    created = False
    if "設定_掲示板" not in titles:
        ws = sh.add_worksheet(title="設定_掲示板", rows="10", cols="2")
        ws.update_cell(1, 1, "ここに先生たちへの連絡事項を入力してください。")
        created = True
    if "成績_定期テスト" not in titles:
        ws = sh.add_worksheet(title="成績_定期テスト", rows="1000", cols="15")
        ws.append_row(['日時', '生徒名', 'テスト種別', '英語', '数学', '国語', '理科', '社会', '総合', '偏差値', '保体', '技術', '家庭', '音楽', '9科総合'])
        created = True
    if "設定_小テスト一覧" not in titles:
        ws = sh.add_worksheet(title="設定_小テスト一覧", rows="100", cols="2")
        ws.append_row(['テスト名', 'スプレッドシートID'])
        created = True
    if "設定_生徒情報" not in titles:
        ws = sh.add_worksheet(title="設定_生徒情報", rows="100", cols="7")
        ws.append_row(['生徒名', '学年', '学校名', '志望校・目的', '受講科目', '能力', 'やる気'])
        created = True
    if created:
        get_worksheet.clear()


@st.cache_data(ttl=600, show_spinner=False)
def _raw_get_student_master():
    """【裏方専用】成功結果だけを10分間キャッシュ（エラー時は例外を投げてキャッシュさせない）"""
    ws = get_worksheet("設定_生徒情報")
    return pd.DataFrame(ws.get_all_records(numericise_ignore=["all"]))


def get_student_master():
    """【全画面からの窓口】robust_api_callで保護しつつ、エラー時はキャッシュ汚染しない"""
    from utils.api_guard import robust_api_call
    return robust_api_call(_raw_get_student_master, fallback_value=pd.DataFrame())


get_student_master.clear = _raw_get_student_master.clear


@st.cache_data(ttl=60)
def get_student_info(student_name):
    """特定の生徒1人だけの詳細情報を取得"""
    ws = get_worksheet("設定_生徒情報")
    records = ws.get_all_records()
    for r in records:
        if r.get('生徒名') == str(student_name):
            return r
    return {}


# --------------------------------------------------
# app.py
# --------------------------------------------------
@st.cache_data(ttl=3600, show_spinner=False)
def _cached_load_system_settings():
    try:
        ws = get_worksheet("設定_システム")
    except gspread.exceptions.WorksheetNotFound:
        return {}

    records = ws.get_all_values()
    if len(records) <= 1:
        return {}

    manager_name = "教室長"
    branches_dict = {}

    for row in records[1:]:
        if len(row) < 4:
            continue
        num = str(row[0]).strip()
        manager = str(row[1]).strip()
        branch = str(row[2]).strip()
        prefix = str(row[3]).strip()

        if manager:
            manager_name = manager
        if num and branch:
            branches_dict[num] = {"branch": branch, "prefix": prefix}

    sorted_nums = sorted(branches_dict.keys(), key=lambda x: int(x) if x.isdigit() else 999)
    sorted_branches = [f"{branches_dict[n]['branch']}:{branches_dict[n]['prefix']}" for n in sorted_nums]
    combined_branches = ", ".join(sorted_branches)
    first_prefix = branches_dict[sorted_nums[0]]['prefix'] if sorted_nums else ""

    return {
        "教室長名": manager_name,
        "メイン校舎名": combined_branches,
        "生徒IDの頭文字": first_prefix
    }


def load_system_settings(raise_on_error=False):
    """システム全体の基本設定を読み込む（APIエラー時はキャッシュせず安全に処理）"""
    try:
        return _cached_load_system_settings()
    except Exception as e:
        print(f"システム設定読み込みエラー: {e}")
        if raise_on_error:
            raise e
        return {}

load_system_settings.clear = _cached_load_system_settings.clear


def save_system_settings(manager_name, branch_name, id_prefix):
    """初回セットアップなどで入力されたシステム設定を保存する"""
    try:
        try:
            ws = get_worksheet("設定_システム")
            records = ws.get_all_values()
            max_num = 0
            for row in records[1:]:
                if len(row) > 0 and str(row[0]).isdigit():
                    max_num = max(max_num, int(row[0]))
            next_num = max_num + 1
        except gspread.exceptions.WorksheetNotFound:
            ws = _get_or_create_worksheet("設定_システム", rows=100, cols=10)
            ws.append_row(["校舎ナンバー", "教室長名", "校舎", "頭文字ID"])
            next_num = 1

        branches = [b.strip() for b in str(branch_name).split(',')]
        rows_to_add = []
        for b in branches:
            if ":" in b:
                name, prefix = b.split(":")
                rows_to_add.append([str(next_num), manager_name, name.strip(), prefix.strip()])
                next_num += 1
        if rows_to_add:
            ws.append_rows(rows_to_add)

        try:
            acc_ws = get_worksheet("設定_アカウント")
            acc_ws.append_row(["admin", "admin123", manager_name, "admin"])
        except Exception:
            pass

        load_system_settings.clear()
        return True
    except Exception as e:
        print(f"システム設定保存エラー: {e}")
        return False


# --------------------------------------------------
# home.py
# --------------------------------------------------
@st.cache_data(ttl=120, show_spinner=False)
def _cached_load_board_message():
    for attempt in range(3):
        try:
            try:
                ws = get_worksheet("設定_掲示板")
            except gspread.exceptions.WorksheetNotFound:
                ws = _get_or_create_worksheet("設定_掲示板", rows=10, cols=2)
                ws.update(values=[["メッセージ", "更新日時"], ["本日の連絡事項はありません。", "---"]], range_name="A1:B2")

            row2_values = ws.row_values(2)
            val = row2_values[0] if len(row2_values) > 0 and row2_values[0] else "本日の連絡事項はありません。"
            updated_at = row2_values[1] if len(row2_values) > 1 and row2_values[1] else "---"
            return {"message": val, "updated_at": updated_at}
        except gspread.exceptions.APIError:
            if attempt < 2:
                time.sleep(2)
            else:
                raise


def load_board_message():
    """掲示板のメッセージと更新日時を取得する"""
    try:
        return _cached_load_board_message()
    except Exception:
        return {
            "message": "⚠️ 現在システムが混み合っています。数分待ってから画面を更新（リロード）してください。",
            "updated_at": "---"
        }


load_board_message.clear = _cached_load_board_message.clear


def save_board_message(message):
    """掲示板のメッセージと更新日時を保存する（日本時間対応）"""
    try:
        ws = get_worksheet("設定_掲示板")
    except gspread.exceptions.WorksheetNotFound:
        ws = _get_or_create_worksheet("設定_掲示板", rows=10, cols=2)
        ws.update(values=[["メッセージ", "更新日時"]], range_name="A1:B1")

    jst = timezone(timedelta(hours=9), 'JST')
    now_str = datetime.now(jst).strftime("%Y/%m/%d %H:%M:%S")

    ws.update(values=[[message, now_str]], range_name="A2:B2")
    load_board_message.clear()


@st.cache_data(ttl=60, show_spinner=False)
def _cached_get_my_messages(receiver_id):
    ws = get_worksheet("連絡_メッセージ")
    all_vals = ws.get_all_values()

    my_msgs = []
    target_id = str(receiver_id).strip().lower()

    for row in all_vals[1:]:
        if len(row) >= 3 and str(row[2]).strip().lower() == target_id:
            my_msgs.append({
                "送信日時": row[0],
                "送信者ID": row[1],
                "受信者ID": row[2],
                "メッセージ内容": row[3] if len(row) >= 4 else "",
                "状態": row[4] if len(row) >= 5 else "未読"
            })
    return sorted(my_msgs, key=lambda x: x['送信日時'], reverse=True)


def get_my_messages(receiver_id):
    """自分（receiver_id）宛てのメッセージを取得する"""
    try:
        return _cached_get_my_messages(receiver_id)
    except Exception:
        return []


get_my_messages.clear = _cached_get_my_messages.clear


def get_all_accounts(force_refresh=False):
    """設定_アカウントシートからIDとパスワードのリストを取得"""
    if force_refresh or 'all_accounts' not in st.session_state:
        try:
            ws = get_worksheet("設定_アカウント")
            records = ws.get_all_records(numericise_ignore=["all"])
            accounts = {}
            for row in records:
                if row.get('ID'):
                    accounts[str(row['ID'])] = row
            st.session_state['all_accounts'] = accounts
        except Exception:
            st.error("アカウントシートの読み込みに失敗しました。")
            return {}
    return st.session_state['all_accounts']


def mark_messages_as_read(receiver_id):
    """自分が受信者のメッセージを「既読」に書き換える（1回のAPI更新に集約）"""
    try:
        ws = get_worksheet("連絡_メッセージ")
        all_values = ws.get_all_values()
        target_receiver = str(receiver_id).strip().lower()

        cells_to_update = []
        for i, row in enumerate(all_values):
            if i == 0 or len(row) < 3:
                continue
            sheet_receiver = str(row[2]).strip().lower()
            status = str(row[4]).strip() if len(row) >= 5 else ""
            if sheet_receiver == target_receiver and status != "既読":
                cells_to_update.append(gspread.Cell(row=i + 1, col=5, value="既読"))

        if cells_to_update:
            ws.update_cells(cells_to_update)
            get_my_messages.clear()
    except Exception as e:
        print(f"既読処理に失敗しました: {e}")


@st.cache_data(ttl=600, show_spinner=False)
def _cached_load_transfer_requests(sheet_id):
    ws = get_worksheet("フォームの回答 1", sheet_id=sheet_id)
    records = ws.get_all_records()
    return pd.DataFrame(records)


def load_transfer_requests(sheet_id):
    """Googleフォームからの振替申請データ（別スプレッドシート）を指定したIDから取得する"""
    try:
        return _cached_load_transfer_requests(sheet_id)
    except Exception as e:
        print(f"振替申請データ取得エラー: {e}")
        return pd.DataFrame()


load_transfer_requests.clear = _cached_load_transfer_requests.clear


# --------------------------------------------------
# attendance_seat.py
# --------------------------------------------------
@st.cache_data(ttl=60, show_spinner=False)
def load_seating_data():
    """スプレッドシートから最新の座席情報を取得する"""
    try:
        ws = get_worksheet("設定_座席表")
    except gspread.exceptions.WorksheetNotFound:
        ws = _get_or_create_worksheet("設定_座席表", rows=20, cols=5)
        init_rows = [["ブース", "生徒名", "状態"]] + [[f"ブース{i}", "-- 空席 --", "出席"] for i in range(1, 7)]
        ws.update(values=init_rows, range_name="A1")

    records = ws.get_all_records()
    seating = {}
    for r in records:
        seating[str(r.get("ブース", ""))] = {
            "生徒名": str(r.get("生徒名", "-- 空席 --")),
            "状態": str(r.get("状態", "出席"))
        }

    if not seating:
        return {f"ブース{i}": {"生徒名": "-- 空席 --", "状態": "出席"} for i in range(1, 7)}
    return seating


def save_seating_data(seating_dict):
    """座席情報をスプレッドシートに一括上書き保存する"""
    ws = _get_or_create_worksheet("設定_座席表", rows=20, cols=5)
    ws.clear()

    data_to_write = [["ブース", "生徒名", "状態"]]
    for booth, info in seating_dict.items():
        data_to_write.append([booth, info["生徒名"], info["状態"]])

    ws.update(values=data_to_write, range_name="A1")
    load_seating_data.clear()


def update_student_info(student_id, name, grade, school, target, subjects, ability, motivation, naishin, dev_score, hw_rate, exam_status="未設定", school_type="未設定", contract_course="", student_type="", parent_email=""):
    ws = get_worksheet("設定_生徒情報")
    all_data = ws.get_all_values()
    header = all_data[0]

    required_cols = ['内申点', '最新偏差値', '宿題履行率', '受験区分', '学校区分', '契約コース', 'タイプ', '保護者メールアドレス']
    missing_cols = [col for col in required_cols if col not in header]
    if missing_cols:
        header.extend(missing_cols)
        ws.update(values=[header], range_name="A1")

    row_index = -1
    for i, row in enumerate(all_data):
        if len(row) > 0 and row[0] == str(student_id):
            row_index = i + 1
            break

    existing_row = all_data[row_index - 1] if row_index != -1 else [""] * len(header)

    row_dict = {
        '生徒ID': str(student_id),
        '生徒名': name,
        '学年': grade,
        '学校名': school,
        '志望校・目的': target,
        '受講科目': subjects,
        '能力': ability,
        'やる気': motivation,
        '内申点': naishin,
        '最新偏差値': dev_score,
        '宿題履行率': hw_rate,
        '受験区分': exam_status,
        '学校区分': school_type,
        '契約コース': contract_course,
        'タイプ': student_type,
        '保護者メールアドレス': parent_email
    }

    row_to_save = []
    for i, col in enumerate(header):
        if col in row_dict:
            row_to_save.append(row_dict[col])
        else:
            val = existing_row[i] if i < len(existing_row) else ""
            row_to_save.append(val)

    if row_index != -1:
        range_label = f"A{row_index}:{gspread.utils.rowcol_to_a1(row_index, len(header))}"
        ws.update(range_name=range_label, values=[row_to_save])
        print(f"ID:{student_id} のデータを更新しました。")
    else:
        ws.append_row(row_to_save)
        print(f"ID:{student_id} を新規登録しました。")

    # ピンポイントで生徒関連のキャッシュのみクリア
    get_student_master.clear()
    get_student_info.clear()


def get_student_quiz_records(student_name):
    """小テスト記録シートから指定生徒の記録を取得する"""
    try:
        worksheet = get_worksheet("小テスト記録")
        all_records = worksheet.get_all_values()
        quiz_records = []
        for row in all_records[1:]:
            if len(row) >= 5 and row[1] == student_name:
                quiz_name = f"{row[2]}_{row[3]}"
                score = row[4]
                quiz_records.append({"quiz_name": quiz_name, "score": score})
        return quiz_records
    except Exception as e:
        print(f"小テスト記録の読み込みエラー: {e}")
        return []


# --------------------------------------------------
# student_details.py
# --------------------------------------------------
def batch_promote_students():
    """全生徒の学年を1つ上げる関数"""
    ws = get_worksheet("設定_生徒情報")
    data = ws.get_all_values()
    if not data or len(data) < 2:
        return False, "データがありません"

    header = data[0]
    if "学年" not in header:
        return False, "「学年」列が見つかりません"

    grade_idx = header.index("学年")
    promotion_map = {
        "小1": "小2", "小2": "小3", "小3": "小4", "小4": "小5", "小5": "小6", "小6": "中1",
        "中1": "中2", "中2": "中3", "中3": "高1",
        "高1": "高2", "高2": "高3", "高3": "卒業"
    }

    promoted_count = 0
    for row in data[1:]:
        if len(row) > grade_idx:
            current_grade = str(row[grade_idx]).strip()
            if current_grade in promotion_map:
                row[grade_idx] = promotion_map[current_grade]
                promoted_count += 1

    if promoted_count > 0:
        ws.update(values=data, range_name="A1")
        get_student_master.clear()
        get_student_info.clear()
        return True, f"{promoted_count}名の生徒を進級させました！"
    else:
        return True, "進級対象の生徒がいませんでした。"


def save_test_score(date, name, test_type, eng, math_score, jpn, sci, soc,
                    dev_eng=None, dev_math=None, dev_jpn=None, dev_sci=None, dev_soc=None,
                    dev_3=None, dev_5=None,
                    pe=None, tech=None, home=None, mus=None, art=None, is_naishin=False,
                    att_eng=None, att_math=None, att_jpn=None, att_sci=None, att_soc=None,
                    att_pe=None, att_gika=None, att_art=None, att_mus=None):
    ws = get_worksheet("成績_定期テスト")
    header = ws.row_values(1)

    required_cols = [
        '日時', '生徒名', 'テスト種別',
        '英語', '数学', '国語', '理科', '社会', '総合',
        '英語 偏差値', '数学 偏差値', '国語 偏差値', '理科 偏差値', '社会 偏差値',
        '偏差値_3科', '偏差値_5科',
        '保体', '技術', '家庭', '美術', '音楽', '9科総合',
        '英語 内申', '数学 内申', '国語 内申', '理科 内申', '社会 内申',
        '保体 内申', '技家 内申', '美術 内申', '音楽 内申',
        '英語 態度', '数学 態度', '国語 態度', '理科 態度', '社会 態度',
        '保体 態度', '技家 態度', '美術 態度', '音楽 態度'
    ]

    missing_cols = [col for col in required_cols if col not in header]
    if missing_cols:
        if len(header) + len(missing_cols) > ws.col_count:
            ws.add_cols(len(missing_cols) + 5)
        header.extend(missing_cols)
        ws.update(values=[header], range_name="A1")

    row_dict = {'日時': date.strftime("%Y/%m/%d"), '生徒名': name, 'テスト種別': test_type}

    if is_naishin:
        row_dict.update({
            '英語 内申': eng if eng is not None else "-",
            '数学 内申': math_score if math_score is not None else "-",
            '国語 内申': jpn if jpn is not None else "-",
            '理科 内申': sci if sci is not None else "-",
            '社会 内申': soc if soc is not None else "-",
            '保体 内申': pe if pe is not None else "-",
            '技家 内申': tech if tech is not None else "-",
            '美術 内申': art if art is not None else "-",
            '音楽 内申': mus if mus is not None else "-",
            '英語 態度': att_eng if att_eng else "-",
            '数学 態度': att_math if att_math else "-",
            '国語 態度': att_jpn if att_jpn else "-",
            '理科 態度': att_sci if att_sci else "-",
            '社会 態度': att_soc if att_soc else "-",
            '保体 態度': att_pe if att_pe else "-",
            '技家 態度': att_gika if att_gika else "-",
            '美術 態度': att_art if att_art else "-",
            '音楽 態度': att_mus if att_mus else "-"
        })
    else:
        scores_5 = [x for x in [eng, math_score, jpn, sci, soc] if x is not None]
        total_5 = sum(scores_5) if scores_5 else "-"
        scores_4 = [x for x in [pe, tech, home, mus, art] if x is not None]
        total_9 = (sum(scores_5) + sum(scores_4)) if (scores_5 and scores_4 and test_type == "期末テスト") else "-"

        devs_5 = [x for x in [dev_eng, dev_math, dev_jpn, dev_sci, dev_soc] if x is not None]
        dev_5_avg = round(sum(devs_5) / len(devs_5), 1) if devs_5 else "-"
        devs_3 = [x for x in [dev_eng, dev_math, dev_jpn] if x is not None]
        dev_3_avg = round(sum(devs_3) / len(devs_3), 1) if devs_3 else "-"

        row_dict.update({
            '英語': eng if eng is not None else "-", '数学': math_score if math_score is not None else "-",
            '国語': jpn if jpn is not None else "-", '理科': sci if sci is not None else "-",
            '社会': soc if soc is not None else "-", '総合': total_5,
            '英語 偏差値': dev_eng if dev_eng is not None else "-",
            '数学 偏差値': dev_math if dev_math is not None else "-",
            '国語 偏差値': dev_jpn if dev_jpn is not None else "-",
            '理科 偏差値': dev_sci if dev_sci is not None else "-",
            '社会 偏差値': dev_soc if dev_soc is not None else "-",
            '偏差値_3科': dev_3_avg,
            '偏差値_5科': dev_5_avg,
            '保体': pe if pe is not None else "-", '技術': tech if tech is not None else "-",
            '家庭': home if home is not None else "-", '音楽': mus if mus is not None else "-",
            '美術': art if art is not None else "-",
            '9科総合': total_9
        })

    row_to_append = [row_dict.get(col, "-") for col in header]
    ws.append_row(row_to_append)
    load_test_scores.clear()


def update_test_score_data(row_idx, date, name, test_type, eng, math_score, jpn, sci, soc,
                           dev_eng=None, dev_math=None, dev_jpn=None, dev_sci=None, dev_soc=None,
                           pe=None, tech=None, home=None, mus=None, art=None, is_naishin=False,
                           att_eng=None, att_math=None, att_jpn=None, att_sci=None, att_soc=None,
                           att_pe=None, att_gika=None, att_art=None, att_mus=None):
    """既存の成績データを上書き修正する関数"""
    ws = get_worksheet("成績_定期テスト")
    header = ws.row_values(1)

    row_dict = {'日時': date.strftime("%Y/%m/%d"), '生徒名': name, 'テスト種別': test_type}

    if is_naishin:
        row_dict.update({
            '英語 内申': eng if eng is not None else "-", '数学 内申': math_score if math_score is not None else "-",
            '国語 内申': jpn if jpn is not None else "-", '理科 内申': sci if sci is not None else "-",
            '社会 内申': soc if soc is not None else "-", '保体 内申': pe if pe is not None else "-",
            '技家 内申': tech if tech is not None else "-", '美術 内申': art if art is not None else "-",
            '音楽 内申': mus if mus is not None else "-",
            '英語 態度': att_eng if att_eng else "-", '数学 態度': att_math if att_math else "-",
            '国語 態度': att_jpn if att_jpn else "-", '理科 態度': att_sci if att_sci else "-",
            '社会 態度': att_soc if att_soc else "-", '保体 態度': att_pe if att_pe else "-",
            '技家 態度': att_gika if att_gika else "-", '美術 態度': att_art if att_art else "-",
            '音楽 態度': att_mus if att_mus else "-"
        })
    else:
        scores_5 = [x for x in [eng, math_score, jpn, sci, soc] if x is not None]
        total_5 = sum(scores_5) if scores_5 else "-"
        scores_4 = [x for x in [pe, tech, home, mus, art] if x is not None]
        total_9 = (sum(scores_5) + sum(scores_4)) if (scores_5 and scores_4 and test_type == "期末テスト") else "-"

        devs_5 = [x for x in [dev_eng, dev_math, dev_jpn, dev_sci, dev_soc] if x is not None]
        dev_5_avg = round(sum(devs_5) / len(devs_5), 1) if devs_5 else "-"
        devs_3 = [x for x in [dev_eng, dev_math, dev_jpn] if x is not None]
        dev_3_avg = round(sum(devs_3) / len(devs_3), 1) if devs_3 else "-"

        row_dict.update({
            '英語': eng if eng is not None else "-", '数学': math_score if math_score is not None else "-",
            '国語': jpn if jpn is not None else "-", '理科': sci if sci is not None else "-",
            '社会': soc if soc is not None else "-", '総合': total_5,
            '英語 偏差値': dev_eng if dev_eng is not None else "-", '数学 偏差値': dev_math if dev_math is not None else "-",
            '国語 偏差値': dev_jpn if dev_jpn is not None else "-", '理科 偏差値': dev_sci if dev_sci is not None else "-",
            '社会 偏差値': dev_soc if dev_soc is not None else "-",
            '偏差値_3科': dev_3_avg, '偏差値_5科': dev_5_avg,
            '保体': pe if pe is not None else "-", '技術': tech if tech is not None else "-",
            '家庭': home if home is not None else "-", '音楽': mus if mus is not None else "-",
            '美術': art if art is not None else "-", '9科総合': total_9
        })

    row_to_update = [row_dict.get(col, "-") for col in header]
    ws.update(values=[row_to_update], range_name=f"A{row_idx}")
    load_test_scores.clear()


# --------------------------------------------------
# conference_report.py
# --------------------------------------------------
def load_quiz_data_from_dedicated_sheet(student_name):
    """小テスト専用シートから特定の生徒のデータだけを読み込む"""
    try:
        df = load_quiz_records()
        if df.empty or '名前' not in df.columns:
            return pd.DataFrame()
        return df[df['名前'] == student_name]
    except Exception:
        return pd.DataFrame()


# --------------------------------------------------
# multi_input.py
# --------------------------------------------------
@st.cache_data(ttl=3600, show_spinner=False)
def _raw_get_all_teacher_names():
    """【裏方専用】成功結果だけを1時間キャッシュ"""
    sheet = get_worksheet("講師マスタ")
    names = sheet.col_values(1)[1:]
    return sorted([name.strip() for name in names if name.strip()])


def get_all_teacher_names():
    """【全画面からの窓口】robust_api_callで保護しつつ、エラー時はキャッシュ汚染しない"""
    from utils.api_guard import robust_api_call
    lst = robust_api_call(_raw_get_all_teacher_names, fallback_value=[])
    return list(lst)


get_all_teacher_names.clear = _raw_get_all_teacher_names.clear


AI_API_LOCK = threading.Lock()


def _is_continuous_skip_row(attendance, advice=""):
    """連続コマ（報告書省略）の自動生成行かどうかを判定する"""
    att_str = str(attendance)
    adv_str = str(advice)
    return (
        "報告書省略" in att_str
        or "報告書統合済み" in adv_str
        or "報告書に統合" in adv_str
    )


def _get_log_worksheet():
    """get_worksheetキャッシュの有無に関わらず「授業ログ統合」シートを取得する"""
    if "get_worksheet" in globals():
        return get_worksheet("授業ログ統合")
    gc = get_gc_client()
    sh = gc.open_by_key(SPREADSHEET_ID)
    return sh.worksheet("授業ログ統合")


def _safe_update_ai_cells(worksheet, row_index, ai_comment, ai_score, retries=3):
    """バックグラウンドスレッド用の安全なY・Z列更新（Read消費なし・簡易リトライ付き）"""
    for attempt in range(retries):
        try:
            worksheet.update(
                values=[[ai_comment, ai_score]],
                range_name=f"Y{row_index}:Z{row_index}"
            )
            return True
        except Exception as e:
            if attempt < retries - 1:
                time.sleep(5 * (attempt + 1))
            else:
                print(f"バックグラウンドAI更新失敗 (行 {row_index}): {e}")
                return False


def background_ai_tasks_bulk(worksheet, start_row, ai_tasks_info):
    """バルク保存後のバックグラウンドAI評価（スキップ対象を除き、行オフセットで正確に更新）"""
    from utils.ai_feedback import generate_ai_feedback

    try:
        for row_offset, student_name, subject, hw_status, concentration, report_text in ai_tasks_info:
            # 念のための二重ガード
            if "報告書統合済み" in str(report_text) or "報告書に統合" in str(report_text):
                continue

            current_row_index = start_row + row_offset
            ai_score, ai_comment = "B", ""

            for attempt in range(5):
                with AI_API_LOCK:
                    ai_score, ai_comment = generate_ai_feedback(
                        student_name=student_name,
                        subject=subject,
                        homework_status=hw_status,
                        concentration=concentration,
                        report_text=report_text
                    )
                    time.sleep(4)

                if "429" in ai_comment or "quota" in ai_comment.lower():
                    wait_time = 45 + random.randint(1, 25)
                    print(f"⚠️ AI制限到達。{wait_time}秒待機して再トライします... (試行 {attempt+1}/5)")
                    time.sleep(wait_time)
                    continue
                else:
                    break

            _safe_update_ai_cells(worksheet, current_row_index, ai_comment, ai_score)
            time.sleep(1)

    except Exception as e:
        print(f"バックグラウンドバルク更新エラー: {e}")


def background_ai_task(worksheet, row_index, student_name, subject, homework_status, concentration, report_text):
    """単発保存後のバックグラウンドAI評価"""
    from utils.ai_feedback import generate_ai_feedback

    ai_score, ai_comment = "B", ""

    for attempt in range(5):
        with AI_API_LOCK:
            ai_score, ai_comment = generate_ai_feedback(
                student_name=student_name,
                subject=subject,
                homework_status=homework_status,
                concentration=concentration,
                report_text=report_text
            )
            time.sleep(4)

        if "429" in ai_comment or "quota" in ai_comment.lower():
            wait_time = 45 + random.randint(1, 25)
            print(f"⚠️ AI制限到達。{wait_time}秒待機して再トライします... (試行 {attempt+1}/5)")
            time.sleep(wait_time)
            continue
        else:
            break

    _safe_update_ai_cells(worksheet, row_index, ai_comment, ai_score)


def save_logs_to_spreadsheet(rows):
    if not rows:
        return True

    worksheet = _get_log_worksheet()

    processed_rows = []
    ai_tasks_info = []

    for idx, raw_row in enumerate(rows):
        # 呼び出し元のリストを破壊しないようコピー（リトライ時の列増殖防止）
        row = list(raw_row[:24])
        while len(row) < 24:
            row.append("")

        attendance = str(row[8])
        advice = str(row[10])

        # 🌟 連続コマ（報告書省略）の行はGemini AI評価をスキップ
        if _is_continuous_skip_row(attendance, advice):
            row.extend(["-", "-"])
            processed_rows.append(row)
            continue

        row.extend(["🔄 AIが考え中...", "-"])
        processed_rows.append(row)

        name = str(row[2])
        subject = str(row[3])
        hw_status = f"出した宿題: {row[13]}P, やった宿題: {row[14]}P"
        report_text = f"【指導アドバイス】{advice} 【保護者連絡】{row[11]} 【次回引継ぎ】{row[12]}"
        concentration = str(row[21])

        # 🌟 行オフセット(idx)を一緒に渡し、スキップ行があっても書き込み行がズレないようにする
        ai_tasks_info.append((idx, name, subject, hw_status, concentration, report_text))

    res = worksheet.append_rows(processed_rows, value_input_option="RAW")
    updated_range = res.get('updates', {}).get('updatedRange', '')
    match = re.search(r'[A-Z]+(\d+)', updated_range)

    if match and ai_tasks_info:
        start_row = int(match.group(1))
        t = threading.Thread(
            target=background_ai_tasks_bulk,
            args=(worksheet, start_row, ai_tasks_info),
            daemon=True
        )
        t.start()

    return True


def save_to_spreadsheet(student_id, name, subject, text_name, advanced_p, quiz_records, date,
                        teacher_name="未入力", class_type="1:1", attendance="出席（通常）",
                        class_slot="-", advice="-", parent_msg="-", next_handover="-",
                        assigned_p=0, completed_p=0, motivation_rank=0, hw_reason="", hw_fix="",
                        next_hw_text="-", next_hw_pages=0, late_time="-", concentration="-",
                        reaction="-", next_bring=""):
    print(f"🌟🌟🌟 保存処理スタート！ ID:{student_id} 生徒名:{name} 🌟🌟🌟")

    worksheet = _get_log_worksheet()
    date_str = date.strftime("%Y/%m/%d") if hasattr(date, 'strftime') else str(date)

    skip_ai = _is_continuous_skip_row(attendance, advice)

    row_data = [
        date_str, student_id, name, subject, text_name, advanced_p, teacher_name,
        class_type, attendance, class_slot, advice, parent_msg, next_handover,
        assigned_p, completed_p, motivation_rank, hw_reason, hw_fix, next_hw_text,
        next_hw_pages, late_time, concentration, reaction, next_bring,
        "-" if skip_ai else "🔄 AIが考え中...",
        "-"
    ]

    res = worksheet.append_row(row_data, value_input_option="RAW")

    if not skip_ai:
        updated_range = res.get('updates', {}).get('updatedRange', '')
        match = re.search(r'[A-Z]+(\d+)', updated_range)
        if match:
            row_index = match.group(1)
            hw_status = f"出した宿題: {assigned_p}P, やった宿題: {completed_p}P"
            report_text = f"【指導アドバイス】{advice}  【保護者連絡】{parent_msg}  【次回引継ぎ】{next_handover}"

            t = threading.Thread(
                target=background_ai_task,
                args=(worksheet, row_index, name, subject, hw_status, concentration, report_text),
                daemon=True
            )
            t.start()

    return True

def get_last_handover(name, subject):
    """「授業ログ統合」シートから特定科目の最新引継ぎ事項を取得"""
    try:
        df = get_all_logs()
        if df.empty or '名前' not in df.columns or '科目' not in df.columns or '次回への引継ぎ' not in df.columns:
            return "（シートの項目が正しく設定されていません）"

        student_df = df[(df['名前'] == name) & (df['科目'] == subject)]
        if student_df.empty:
            return f"（{subject} の過去の記録は見つかりませんでした）"

        last_note = student_df['次回への引継ぎ'].iloc[-1]
        if pd.notna(last_note) and str(last_note).strip() not in ["", "-", "nan"]:
            return str(last_note)
        return "（前回の引継ぎ事項は空欄でした）"
    except Exception as e:
        return f"（データ取得エラー: {e}）"


def get_last_homework_info(name, subject):
    """前回の『次回の宿題テキスト』と『ページ数（範囲）』を取得"""
    try:
        df = get_all_logs()
        if df.empty or '名前' not in df.columns or '科目' not in df.columns:
            return "なし", "-"
        if '次回の宿題テキスト' not in df.columns or '次回の宿題ページ数' not in df.columns:
            return "なし", "-"

        student_df = df[(df['名前'] == name) & (df['科目'] == subject)]
        if student_df.empty:
            return "なし", "-"

        text_name = student_df['次回の宿題テキスト'].iloc[-1]
        pages = student_df['次回の宿題ページ数'].iloc[-1]

        text_name_str = str(text_name).strip() if pd.notna(text_name) else ""
        pages_str = str(pages).strip() if pd.notna(pages) else ""

        final_text = text_name_str if text_name_str and text_name_str not in ["-", "nan"] else "なし"
        final_pages = pages_str if pages_str and pages_str != "nan" else "-"
        return final_text, final_pages
    except Exception:
        return "なし", "-"


def get_last_page_from_sheet(name, subject):
    """特定科目の前回の終了ページ（進捗）を取得"""
    try:
        df = get_all_logs()
        if df.empty or '名前' not in df.columns or '科目' not in df.columns:
            return 0

        student_df = df[(df['名前'] == name) & (df['科目'] == subject)]
        if student_df.empty:
            return 0

        col_name = '終了ページ' if '終了ページ' in df.columns else 'ページ数' if 'ページ数' in df.columns else None
        if not col_name:
            return 0

        last_page = student_df[col_name].iloc[-1]
        if pd.isna(last_page) or str(last_page).strip() in ["", "-", "nan"]:
            return 0

        try:
            return int(float(last_page))
        except ValueError:
            return str(last_page)
    except Exception:
        return 0


def save_self_study_record(date, name, start_time, end_time, break_time, actual_minutes, subject, content, points, grade_category="その他"):
    """自習の記録を全体シートと学年別シートの2箇所に同時保存する"""
    from utils.config import SELF_STUDY_SHEET_IDS

    max_retries = 3
    for attempt in range(max_retries):
        try:
            settings = load_system_settings()
            sys_branch = settings.get("メイン校舎名", "")

            branch_dict = {}
            if sys_branch:
                for b in sys_branch.split(', '):
                    if ':' in b:
                        b_name, pref = b.split(':')
                        branch_dict[pref.lower()] = b_name

            student_master = get_student_master()
            student_row = student_master[student_master['生徒名'] == name] if not student_master.empty else pd.DataFrame()

            target_branch_name = "その他"
            if not student_row.empty:
                s_id = str(student_row['生徒ID'].values[0]).lower()
                for pref, b_name in branch_dict.items():
                    if s_id.startswith(pref):
                        target_branch_name = b_name
                        break

            row_data = [
                str(date), name, subject, actual_minutes,
                str(start_time), str(end_time), break_time, content, points
            ]

            def append_and_format_date(sheet, data):
                res = sheet.append_row(data, value_input_option="USER_ENTERED")
                updated_range = res.get('updates', {}).get('updatedRange', '')
                match = re.search(r'[A-Z]+(\d+)', updated_range)
                last_row = int(match.group(1)) if match else len(sheet.col_values(1))
                sheet.format(f"A{last_row}", {
                    "numberFormat": {"type": "DATE", "pattern": "yyyy/mm/dd"}
                })

            worksheet_main = get_worksheet("自習記録")
            append_and_format_date(worksheet_main, row_data)

            target_sheet_id = SELF_STUDY_SHEET_IDS.get(target_branch_name, {}).get(grade_category)
            if target_sheet_id and not target_sheet_id.startswith("ここ"):
                worksheet_sub = get_worksheet("自習記録", sheet_id=target_sheet_id)
                append_and_format_date(worksheet_sub, row_data)

            return True, "成功"
        except Exception as e:
            if attempt < max_retries - 1:
                time.sleep(2)
                continue
            return False, str(e)


def add_new_textbook(new_name):
    """新規テキストを登録する"""
    try:
        worksheet = get_worksheet("テキスト情報一覧")
        worksheet.append_row([new_name, "-", "-", "-", "-"])
        get_textbook_master.clear()
        get_textbook_master_raw.clear()
        get_textbook_page_master.clear()
        return True
    except Exception as e:
        st.error(f"🚨 新規テキストの裏側でエラー発生: {e}")
        return False


@st.cache_data(ttl=600, show_spinner=False)
def _cached_get_textbook_master():
    worksheet = get_worksheet("テキスト情報一覧")
    records = worksheet.get_all_records(numericise_ignore=["all"])

    master_dict = {}
    for row in records:
        text_name = str(row.get("テキスト", "")).strip()
        chap = str(row.get("章", "")).strip()
        chap_name = str(row.get("単元名", row.get("章名", ""))).strip()
        if text_name and chap:
            if text_name not in master_dict:
                master_dict[text_name] = {}
            master_dict[text_name][chap] = chap_name
    return master_dict


def get_textbook_master():
    """テキストと章、および単元名を取得する"""
    try:
        return _cached_get_textbook_master()
    except Exception as e:
        print(f"マスタ取得の裏側でエラー発生: {e}")
        return {}


get_textbook_master.clear = _cached_get_textbook_master.clear


def load_textbook_data():
    """テキスト情報一覧シートの全データを DataFrame で取得する"""
    try:
        worksheet = get_worksheet("テキスト情報一覧")
        records = worksheet.get_all_records(numericise_ignore=["all"])
        return pd.DataFrame(records)
    except Exception as e:
        st.error(f"❌ テキスト情報シート読み込みエラー: {e}")
        return pd.DataFrame()


def update_student_homework_rate(student_name, *args):
    """統合ログから今月の宿題・小テストデータを集計し、生徒マスターを自動更新する"""
    from utils.calc_logic import calculate_quiz_points, calculate_motivation_rank
    import datetime as _dt

    df_all = get_all_logs()
    if df_all.empty or "APIエラー発生" in df_all.columns:
        return

    name_col = '名前' if '名前' in df_all.columns else '生徒名'
    df_student = df_all[df_all[name_col] == student_name].copy()
    if df_student.empty:
        return

    df_student['日時'] = pd.to_datetime(df_student['日時'], format='mixed', errors='coerce')
    today = _dt.date.today()
    df_this_month = df_student[
        (df_student['日時'].dt.month == today.month) &
        (df_student['日時'].dt.year == today.year)
    ]
    if df_this_month.empty:
        return

    total_assigned = 0
    total_completed = 0
    assigned_col = '出した宿題P' if '出した宿題P' in df_this_month.columns else '指示ページ数'
    completed_col = 'やった宿題P' if 'やった宿題P' in df_this_month.columns else '実施ページ数'

    if assigned_col in df_this_month.columns and completed_col in df_this_month.columns:
        total_assigned = pd.to_numeric(df_this_month[assigned_col], errors='coerce').fillna(0).sum()
        total_completed = pd.to_numeric(df_this_month[completed_col], errors='coerce').fillna(0).sum()

    hw_rate = round(min(100.0, (total_completed / total_assigned) * 100), 1) if total_assigned > 0 else 0.0

    df_quiz = load_quiz_records()
    total_points = 0
    if not df_quiz.empty and "APIエラー発生" not in df_quiz.columns:
        q_name_col = '名前' if '名前' in df_quiz.columns else '生徒名'
        df_q_student = df_quiz[df_quiz[q_name_col] == student_name].copy()
        if not df_q_student.empty:
            df_q_student['日時'] = pd.to_datetime(df_q_student['日時'], format='mixed', errors='coerce')
            df_q_month = df_q_student[
                (df_q_student['日時'].dt.month == today.month) &
                (df_q_student['日時'].dt.year == today.year)
            ]
            if '点数' in df_q_month.columns:
                scores = pd.to_numeric(df_q_month['点数'], errors='coerce').dropna()
                for s in scores:
                    total_points += calculate_quiz_points(s)

    new_motivation = calculate_motivation_rank(hw_rate, total_points, 0)
    _update_student_master_row(student_name, hw_rate, new_motivation)


def _update_student_master_row(student_name, hw_rate, motivation_rank):
    """設定_生徒情報シートの該当生徒の行だけをピンポイントで更新（通信最小化版）"""
    try:
        ws = get_worksheet("設定_生徒情報")
        header = ws.row_values(1)
        if not header:
            return

        try:
            name_idx = header.index("生徒名")
            hw_idx = header.index("宿題履行率")
            mot_idx = header.index("やる気ランク")
        except ValueError:
            return

        names_col = ws.col_values(name_idx + 1)
        for i in range(1, len(names_col)):
            if names_col[i] == student_name:
                cells = [
                    gspread.Cell(row=i + 1, col=hw_idx + 1, value=f"{hw_rate}%"),
                    gspread.Cell(row=i + 1, col=mot_idx + 1, value=motivation_rank)
                ]
                ws.update_cells(cells)
                get_student_master.clear()
                break
    except Exception as e:
        print(f"生徒マスター更新エラー: {e}")


@st.cache_data(ttl=3600, show_spinner=False)
def _cached_get_type_advice_dict():
    worksheet = get_worksheet("設定_生徒タイプ")
    all_records = worksheet.get_all_values()
    advice_dict = {}
    for row in all_records[1:]:
        if len(row) >= 2:
            type_name = row[0].strip()
            advice = row[1].strip()
            if type_name and advice:
                advice_dict[type_name] = advice
    return advice_dict


def get_type_advice_dict():
    """「設定_生徒タイプ」シートからタイプ名とアドバイス内容を取得する"""
    try:
        return _cached_get_type_advice_dict()
    except Exception as e:
        print(f"生徒タイプ設定の読み込みエラー: {e}")
        return {
            "充実": "【充実タイプ】成長を実感できる小さなステップを提示し、達成感を味わわせましょう。",
            "訓練": "【訓練タイプ】日々のルーチンや計画ができているかをチェックし、継続を褒めましょう。",
            "実用": "【実用タイプ】この単元が将来どう役立つか、試験でどう活きるか目的を伝えましょう。",
            "関係": "【関係タイプ】まずは感情に寄り添い、安心感と信頼関係を築く声かけをしましょう。",
            "自尊": "【自尊タイプ】本人の工夫や個性を尊重し、できるだけ本人に考えさせて認めましょう。",
            "報酬": "【報酬タイプ】頑張ったことに対して、明確なご褒美（ポイントや称賛）を与えましょう。"
        }


get_type_advice_dict.clear = _cached_get_type_advice_dict.clear


def save_draft_to_sheet(username, draft_data):
    """【下書き機能】zlib圧縮＋Base64で保存（5万文字対策＆A列のみ検索）"""
    try:
        ws = get_worksheet("下書き保存")

        compressed = zlib.compress(pickle.dumps(draft_data), level=9)
        b64_data = "ZLIB:" + base64.b64encode(compressed).decode('utf-8')

        if len(b64_data) > 49000:
            print(f"下書き保存エラー: 圧縮後も文字数上限を超過 ({len(b64_data)}文字)")
            return False, None

        jst = timezone(timedelta(hours=9), 'JST')
        now_str = datetime.now(jst).strftime("%Y/%m/%d %H:%M:%S")

        usernames = ws.col_values(1)
        target_row = -1
        for i, u in enumerate(usernames):
            if u == username:
                target_row = i + 1
                break

        if target_row != -1:
            ws.update(range_name=f"A{target_row}:C{target_row}", values=[[username, b64_data, now_str]])
        else:
            ws.append_row([username, b64_data, now_str])
        return True, now_str
    except Exception as e:
        print(f"下書き保存エラー: {e}")
        return False, None


def load_draft_from_sheet(username):
    """【下書き機能】該当ユーザーの行だけを取得して復元（ZLIB圧縮・旧形式どちらも対応）"""
    try:
        ws = get_worksheet("下書き保存")
        usernames = ws.col_values(1)
        target_row = -1
        for i, u in enumerate(usernames):
            if u == username:
                target_row = i + 1
                break

        if target_row == -1:
            return None, None

        row = ws.row_values(target_row)
        if len(row) >= 3 and row[1]:
            raw_b64 = row[1]
            timestamp = row[2]
            if raw_b64.startswith("ZLIB:"):
                draft_data = pickle.loads(zlib.decompress(base64.b64decode(raw_b64[5:])))
            else:
                draft_data = pickle.loads(base64.b64decode(raw_b64))
            return draft_data, timestamp
        return None, None
    except Exception as e:
        print(f"下書き読み込みエラー: {e}")
        return None, None


def delete_draft_from_sheet(username):
    """【下書き機能】保存データを空にする（A列のみ検索）"""
    try:
        ws = get_worksheet("下書き保存")
        usernames = ws.col_values(1)
        for i, u in enumerate(usernames):
            if u == username:
                ws.update(range_name=f"B{i+1}:C{i+1}", values=[["", ""]])
                return True
        return True
    except Exception as e:
        print(f"下書き削除エラー: {e}")
        return False


# --------------------------------------------------
# edit_input.py
# --------------------------------------------------
def update_lesson_record_in_sheet(date_str, student_name, class_slot, new_data):
    """指定された「日付・生徒名・授業コマ」に一致する行を上書きする"""
    try:
        ws = get_worksheet("授業ログ統合")
        all_values = ws.get_all_values()
        if not all_values:
            return False

        header = all_values[0]
        target_row_idx = -1
        existing_row = None

        for i, row in enumerate(all_values):
            if i == 0:
                continue
            row_dict = dict(zip(header, row))
            if str(row_dict.get('日時', '')).startswith(date_str) and row_dict.get('名前') == student_name and row_dict.get('授業コマ') == class_slot:
                target_row_idx = i + 1
                existing_row = row
                break

        if target_row_idx == -1:
            return False

        for col_name, new_val in new_data.items():
            if col_name in header:
                col_idx = header.index(col_name)
                while len(existing_row) <= col_idx:
                    existing_row.append("")
                existing_row[col_idx] = str(new_val)

        range_label = f"A{target_row_idx}:{gspread.utils.rowcol_to_a1(target_row_idx, len(header))}"
        ws.update(range_name=range_label, values=[existing_row])
        get_all_logs.clear()
        return True
    except Exception as e:
        print(f"修正上書き中にエラー発生: {e}")
        return False


def update_quiz_record_in_sheet(date_str, student_name, quiz_name, old_unit, new_unit, new_score):
    """指定された「日付・生徒名・テスト名・元の単元」に一致する小テストを上書きする"""
    try:
        ws = get_worksheet("小テスト記録")
        all_values = ws.get_all_values()
        if not all_values:
            return False

        header = all_values[0]
        target_row_idx = -1
        existing_row = None

        for i, row in enumerate(all_values):
            if i == 0:
                continue
            row_dict = dict(zip(header, row))
            if str(row_dict.get('日時', '')).startswith(date_str) and \
               row_dict.get('名前') == student_name and \
               row_dict.get('テキスト') == quiz_name and \
               str(row_dict.get('単元', '')) == str(old_unit):
                target_row_idx = i + 1
                existing_row = row
                break

        if target_row_idx == -1:
            return False

        if '単元' in header:
            existing_row[header.index('単元')] = str(new_unit)
        if '点数' in header:
            existing_row[header.index('点数')] = str(new_score)

        range_label = f"A{target_row_idx}:{gspread.utils.rowcol_to_a1(target_row_idx, len(header))}"
        ws.update(range_name=range_label, values=[existing_row])
        load_quiz_records.clear()
        return True
    except Exception as e:
        print(f"小テスト修正上書き中にエラー発生: {e}")
        return False


# --------------------------------------------------
# dashboard.py
# --------------------------------------------------
@st.cache_data(ttl=60, show_spinner=False)
def _cached_load_quiz_records():
    ws = get_worksheet("小テスト記録")
    return pd.DataFrame(ws.get_all_records())


def load_quiz_records():
    """全員共通の「小テスト記録」シートから全データを読み込む"""
    try:
        return _cached_load_quiz_records()
    except Exception as e:
        print(f"Error loading quiz records: {e}")
        return pd.DataFrame()


load_quiz_records.clear = _cached_load_quiz_records.clear


@st.cache_data(ttl=60)
def get_quiz_maker_sheets():
    ws = get_worksheet("設定_小テスト一覧")
    records = ws.get_all_records()

    quiz_data = {}
    for row in records:
        name = str(row.get('テスト名', ''))
        if name:
            raw_marks = row.get('満点', 100)
            try:
                full_marks = float(raw_marks)
            except ValueError:
                full_marks = 100.0

            raw_size = str(row.get('用紙サイズ', 'A4')).strip()
            paper_size = raw_size if raw_size else "A4"

            quiz_data[name] = {
                "id": str(row.get('スプレッドシートID', '')),
                "full_marks": full_marks,
                "サイズ": paper_size
            }
    return quiz_data


def get_student_self_study_points(student_name):
    """「自習記録」シートから指定した生徒の累計獲得ポイントを取得する"""
    try:
        worksheet = get_worksheet("自習記録")
        all_records = worksheet.get_all_values()
        total_points = 0
        for row in all_records[1:]:
            if len(row) >= 8 and row[1] == student_name:
                try:
                    total_points += int(row[7])
                except ValueError:
                    continue
        return total_points
    except Exception as e:
        print(f"自習ポイントの読み込みエラー: {e}")
        return 0


@st.cache_data(ttl=60)
def load_test_scores():
    ws = get_worksheet("成績_定期テスト")
    return pd.DataFrame(ws.get_all_records())


def update_quiz_master_defaults(selected_quiz_names):
    """「設定_小テスト一覧」シートのE列（デフォルト表示フラグ）を一括更新する"""
    try:
        ws = get_worksheet("設定_小テスト一覧")
        all_values = ws.get_all_values()
        if not all_values:
            return False

        new_e_col = [["デフォルト"]]
        for row in all_values[1:]:
            t_name = str(row[0]).strip() if len(row) > 0 else ""
            new_e_col.append(["ON"] if t_name in selected_quiz_names else [""])

        end_row = len(all_values)
        ws.update(values=new_e_col, range_name=f"E1:E{end_row}")

        get_quiz_master_dict.clear()
        get_quiz_maker_sheets.clear()
        return True
    except Exception as e:
        print(f"デフォルト設定の更新エラー: {e}")
        return False


# --------------------------------------------------
# self_study_edit.py
# --------------------------------------------------
def update_self_study_record(target_data, new_data):
    """過去の自習記録を修正・上書き保存する（全体シートと学年別シートの2箇所同時対応）"""
    from utils.config import SELF_STUDY_SHEET_IDS

    try:
        settings = load_system_settings()
        sys_branch = settings.get("メイン校舎名", "")
        branch_dict = {}
        if sys_branch:
            for b in sys_branch.split(', '):
                if ':' in b:
                    b_name, pref = b.split(':')
                    branch_dict[pref.lower()] = b_name

        student_master = get_student_master()
        target_name = target_data.get("名前")
        student_row = student_master[student_master['生徒名'] == target_name] if not student_master.empty else pd.DataFrame()

        target_branch_name = "その他"
        grade_category = "その他"
        if not student_row.empty:
            s_id = str(student_row['生徒ID'].values[0]).lower()
            grade_raw = str(student_row['学年'].values[0])
            for pref, b_name in branch_dict.items():
                if s_id.startswith(pref):
                    target_branch_name = b_name
                    break
            if "小" in grade_raw:
                grade_category = "小学生"
            elif "中" in grade_raw:
                grade_category = "中学生"
            elif "高" in grade_raw:
                grade_category = "高校生"

        target_sheets = [SPREADSHEET_ID]
        sub_sheet_id = SELF_STUDY_SHEET_IDS.get(target_branch_name, {}).get(grade_category)
        if sub_sheet_id and not sub_sheet_id.startswith("ここ"):
            target_sheets.append(sub_sheet_id)

        success_flag = False
        for sheet_id in target_sheets:
            try:
                ws = get_worksheet("自習記録", sheet_id=sheet_id)
                records = ws.get_all_values()
                if not records:
                    continue

                header = records[0]
                col_idx = {}
                for i, name in enumerate(header):
                    clean_name = str(name).strip()
                    if "日付" in clean_name: col_idx["日付"] = i
                    elif "名前" in clean_name: col_idx["名前"] = i
                    elif "開始" in clean_name: col_idx["開始"] = i
                    elif "終了" in clean_name: col_idx["終了"] = i
                    elif "科目" in clean_name: col_idx["科目"] = i
                    elif "内容" in clean_name: col_idx["内容"] = i
                    elif "休憩" in clean_name: col_idx["休憩"] = i
                    elif "実質" in clean_name: col_idx["実質"] = i
                    elif "ポイント" in clean_name or "pt" in clean_name.lower(): col_idx["獲得pt"] = i

                target_row_idx = -1
                for i, row in enumerate(records[1:], start=2):
                    if len(row) > max(col_idx.values(), default=0):
                        r_name = row[col_idx.get("名前", -1)]
                        r_date = row[col_idx.get("日付", -1)]
                        r_start = row[col_idx.get("開始", -1)]
                        if str(r_name).strip() == str(target_name).strip() and \
                           str(r_date).strip() == str(target_data.get("日付")).strip() and \
                           str(r_start).strip()[:5] == str(target_data.get("開始")).strip()[:5]:
                            target_row_idx = i
                            break

                if target_row_idx != -1:
                    update_cells = []
                    for new_key, val in new_data.items():
                        if new_key in col_idx:
                            c_idx = col_idx[new_key] + 1
                            update_cells.append(gspread.Cell(target_row_idx, c_idx, val))
                    if update_cells:
                        ws.update_cells(update_cells, value_input_option='USER_ENTERED')
                        success_flag = True
            except Exception as e:
                print(f"シート({sheet_id})の更新スキップ: {e}")
                continue

        if success_flag:
            return True, "成功"
        return False, "修正対象の記録が見つかりませんでした。"
    except Exception as e:
        return False, str(e)


def delete_self_study_record(target_data):
    """過去の自習記録を削除する（全体シートと学年別シートの2箇所同時対応）"""
    from utils.config import SELF_STUDY_SHEET_IDS

    try:
        settings = load_system_settings()
        sys_branch = settings.get("メイン校舎名", "")
        branch_dict = {}
        if sys_branch:
            for b in sys_branch.split(', '):
                if ':' in b:
                    b_name, pref = b.split(':')
                    branch_dict[pref.lower()] = b_name

        student_master = get_student_master()
        target_name = target_data.get("名前")
        student_row = student_master[student_master['生徒名'] == target_name] if not student_master.empty else pd.DataFrame()

        target_branch_name = "その他"
        grade_category = "その他"
        if not student_row.empty:
            s_id = str(student_row['生徒ID'].values[0]).lower()
            grade_raw = str(student_row['学年'].values[0])
            for pref, b_name in branch_dict.items():
                if s_id.startswith(pref):
                    target_branch_name = b_name
                    break
            if "小" in grade_raw:
                grade_category = "小学生"
            elif "中" in grade_raw:
                grade_category = "中学生"
            elif "高" in grade_raw:
                grade_category = "高校生"

        target_sheets = [SPREADSHEET_ID]
        sub_sheet_id = SELF_STUDY_SHEET_IDS.get(target_branch_name, {}).get(grade_category)
        if sub_sheet_id and not sub_sheet_id.startswith("ここ"):
            target_sheets.append(sub_sheet_id)

        success_flag = False
        for sheet_id in target_sheets:
            try:
                ws = get_worksheet("自習記録", sheet_id=sheet_id)
                records = ws.get_all_values()
                if not records:
                    continue

                header = records[0]
                col_idx = {}
                for i, name in enumerate(header):
                    clean_name = str(name).strip()
                    if "日付" in clean_name: col_idx["日付"] = i
                    elif "名前" in clean_name: col_idx["名前"] = i
                    elif "開始" in clean_name: col_idx["開始"] = i

                target_row_idx = -1
                for i, row in enumerate(records[1:], start=2):
                    if len(row) > max(col_idx.values(), default=0):
                        r_name = row[col_idx.get("名前", -1)]
                        r_date = row[col_idx.get("日付", -1)]
                        r_start = row[col_idx.get("開始", -1)]
                        if str(r_name).strip() == str(target_name).strip() and \
                           str(r_date).strip() == str(target_data.get("日付")).strip() and \
                           str(r_start).strip()[:5] == str(target_data.get("開始")).strip()[:5]:
                            target_row_idx = i
                            break

                if target_row_idx != -1:
                    ws.delete_rows(target_row_idx)
                    success_flag = True
            except Exception as e:
                print(f"シート({sheet_id})の削除スキップ: {e}")
                continue

        if success_flag:
            return True, "成功"
        return False, "削除対象の記録が見つかりませんでした。"
    except Exception as e:
        return False, str(e)


# --------------------------------------------------
# self_study_dashboard.py
# --------------------------------------------------
def load_self_study_data():
    """自習記録シートから全データを取得してDataFrameで返す"""
    try:
        worksheet = get_worksheet("自習記録")
        data = worksheet.get_all_records()
        return pd.DataFrame(data)
    except Exception as e:
        print(f"自習記録の読み込みエラー: {e}")
        return pd.DataFrame()


def sync_self_study_settings_add(student_id, name, grade_raw):
    """新入生を自習管理スプレッドシートの「設定」シートに自動追加する"""
    from utils.config import SELF_STUDY_SHEET_IDS

    settings = load_system_settings()
    sys_branch = settings.get("メイン校舎名", "")
    branch_dict = {}
    if sys_branch:
        for b in sys_branch.split(', '):
            if ':' in b:
                b_name, pref = b.split(':')
                branch_dict[pref.lower()] = b_name

    prefix = str(student_id)[0].lower()
    target_branch_name = branch_dict.get(prefix)
    if not target_branch_name:
        return False, f"ID頭文字 '{prefix}' に対応する校舎が見つかりません"

    grade_category = "その他"
    if "小" in grade_raw:
        grade_category = "小学生"
    elif "中" in grade_raw:
        grade_category = "中学生"
    elif "高" in grade_raw:
        grade_category = "高校生"

    target_sheet_id = SELF_STUDY_SHEET_IDS.get(target_branch_name, {}).get(grade_category)
    if not target_sheet_id or target_sheet_id.startswith("ここ"):
        return True, "対象外"

    try:
        sh = get_spreadsheet(target_sheet_id)
        worksheet = get_worksheet("設定", sheet_id=target_sheet_id)

        records_a_col = worksheet.col_values(1)
        next_row = len(records_a_col) + 1
        worksheet.update_cell(next_row, 1, name)

        try:
            sh.worksheet(name)
        except gspread.exceptions.WorksheetNotFound:
            template_ws = get_worksheet("テンプレート", sheet_id=target_sheet_id)
            new_ws = sh.duplicate_sheet(template_ws.id, new_sheet_name=name)

            formulas = template_ws.get("B8:B12", value_render_option="FORMULA")
            new_formulas = []
            for row in formulas:
                if row and len(row) > 0:
                    f_str = str(row[0]).replace("'設定'!A1", f'"{name}"')
                    new_formulas.append([f_str])
                else:
                    new_formulas.append([""])

            new_ws.update(values=new_formulas, range_name="B8:B12", value_input_option="USER_ENTERED")
        return True, "成功"
    except Exception as e:
        return False, str(e)


def sync_self_study_settings_remove(student_id, name):
    """退塾生を自習管理スプレッドシートの「設定」シートから自動削除する"""
    from utils.config import SELF_STUDY_SHEET_IDS

    settings = load_system_settings()
    sys_branch = settings.get("メイン校舎名", "")
    branch_dict = {}
    if sys_branch:
        for b in sys_branch.split(', '):
            if ':' in b:
                b_name, pref = b.split(':')
                branch_dict[pref.lower()] = b_name

    prefix = str(student_id)[0].lower()
    target_branch_name = branch_dict.get(prefix)
    if not target_branch_name:
        return False, f"ID頭文字 '{prefix}' に対応する校舎が見つかりません"

    target_grade_sheets = SELF_STUDY_SHEET_IDS.get(target_branch_name, {})

    try:
        for sheet_id in target_grade_sheets.values():
            if not sheet_id or sheet_id.startswith("ここ"):
                continue
            try:
                sh = get_spreadsheet(sheet_id)
                worksheet = get_worksheet("設定", sheet_id=sheet_id)

                records = worksheet.col_values(1)
                if name in records:
                    row_idx = records.index(name) + 1
                    worksheet.delete_rows(row_idx)

                    protected_sheets = ['設定', 'テンプレート', '自習記録', '棒グラフ']
                    if name not in protected_sheets:
                        try:
                            target_ws = sh.worksheet(name)
                            sh.del_worksheet(target_ws)
                        except Exception:
                            pass
            except Exception:
                continue
        return True, "成功"
    except Exception as e:
        return False, str(e)


def update_self_study_dashboard_date(sheet_id, year, month):
    """自習ダッシュボードの年月（設定シートのC1, D1）を更新する"""
    try:
        worksheet = get_worksheet("設定", sheet_id=sheet_id)
        worksheet.update(values=[[year, month]], range_name="C1:D1")
        return True, "成功"
    except Exception as e:
        return False, str(e)


# --------------------------------------------------
# student_portal.py
# --------------------------------------------------
def move_student_to_inactive_sheet(student_id):
    """現役の生徒情報を退塾生用シートに移動し、現役名簿から削除する"""
    try:
        ws_active = get_worksheet("設定_生徒情報")
        records = ws_active.get_all_records()

        row_idx = None
        student_data = None
        for i, row in enumerate(records):
            if str(row.get("生徒ID")).strip() == str(student_id).strip():
                row_idx = i + 2
                student_data = list(row.values())
                break

        if not row_idx or not student_data:
            return False, "対象の生徒データが見つかりませんでした。"

        try:
            ws_inactive = get_worksheet("退塾生情報")
        except gspread.exceptions.WorksheetNotFound:
            headers = ws_active.row_values(1)
            ws_inactive = _get_or_create_worksheet("退塾生情報", rows=500, cols=len(headers))
            ws_inactive.append_row(headers)

        ws_inactive.append_row(student_data)
        ws_active.delete_rows(row_idx)

        get_student_master.clear()
        get_student_info.clear()
        return True, "成功"
    except Exception as e:
        return False, str(e)


# --------------------------------------------------
# quiz_dashboard.py
# --------------------------------------------------
@st.cache_data(ttl=600, show_spinner=False)
def _cached_get_quiz_master_dict():
    worksheet = get_worksheet("設定_小テスト一覧")
    all_records = worksheet.get_all_values()
    master_dict = {}

    for row in all_records[1:]:
        if len(row) >= 3:
            quiz_key = f"{row[0]}_{row[1]}"
            try:
                full_marks = float(row[2])
            except ValueError:
                full_marks = 100

            paper_size = row[3].strip() if len(row) >= 4 and row[3].strip() != "" else "A4"
            is_default = bool(len(row) >= 5 and str(row[4]).strip() != "")

            master_dict[quiz_key] = {
                "full_marks": full_marks,
                "サイズ": paper_size,
                "is_default": is_default
            }
    return master_dict


def get_quiz_master_dict():
    """「設定_小テスト一覧」シートから対応表を取得する"""
    try:
        return _cached_get_quiz_master_dict()
    except Exception as e:
        print(f"小テスト設定の読み込みエラー: {e}")
        return {}


get_quiz_master_dict.clear = _cached_get_quiz_master_dict.clear


def save_quizzes_to_dedicated_sheet(rows):
    """【バルク対応】小テスト専用シートに複数の記録を一括保存する"""
    if not rows:
        return True
    ws = get_worksheet("小テスト記録")
    ws.append_rows(rows, value_input_option="RAW")
    return True


def update_quiz_record(target_data, new_data):
    """小テストの特定の記録を探して書き換える"""
    try:
        ws = get_worksheet("小テスト記録")
        all_records = ws.get_all_values()
        if not all_records:
            return False

        header = all_records[0]
        idx_date = header.index("日時")
        idx_name = header.index("名前")
        idx_quiz = header.index("テキスト")
        idx_unit = header.index("単元")
        idx_score = header.index("点数")

        target_row_number = None
        for i in range(len(all_records) - 1, 0, -1):
            row = all_records[i]
            if len(row) > idx_score:
                if (str(row[idx_name]) == str(target_data["名前"]) and
                    str(row[idx_date]) == str(target_data["日時"]) and
                    str(row[idx_quiz]) == str(target_data["テキスト"]) and
                    str(row[idx_unit]) == str(target_data["単元"])):
                    target_row_number = i + 1
                    break

        if target_row_number:
            cells_to_update = [
                gspread.Cell(row=target_row_number, col=idx_date + 1, value=new_data["日時"]),
                gspread.Cell(row=target_row_number, col=idx_unit + 1, value=new_data["単元"]),
                gspread.Cell(row=target_row_number, col=idx_score + 1, value=new_data["点数"])
            ]
            ws.update_cells(cells_to_update, value_input_option='RAW')
            load_quiz_records.clear()
            return True
        else:
            print("更新対象の行が見つかりませんでした")
            return False
    except Exception as e:
        print(f"小テスト更新エラー: {e}")
        return False


def delete_quiz_record(target_data):
    """小テストの特定の記録を探して行ごと削除する"""
    try:
        ws = get_worksheet("小テスト記録")
        all_records = ws.get_all_values()
        if not all_records:
            return False

        header = all_records[0]
        idx_date = header.index("日時")
        idx_name = header.index("名前")
        idx_quiz = header.index("テキスト")
        idx_unit = header.index("単元")

        target_row_number = None
        for i in range(len(all_records) - 1, 0, -1):
            row = all_records[i]
            if len(row) > idx_unit:
                if (str(row[idx_name]) == str(target_data["名前"]) and
                    str(row[idx_date]) == str(target_data["日時"]) and
                    str(row[idx_quiz]) == str(target_data["テキスト"]) and
                    str(row[idx_unit]) == str(target_data["単元"])):
                    target_row_number = i + 1
                    break

        if target_row_number:
            ws.delete_rows(target_row_number)
            load_quiz_records.clear()
            return True
        else:
            print("削除対象の行が見つかりませんでした")
            return False
    except Exception as e:
        print(f"小テスト削除エラー: {e}")
        return False


# --------------------------------------------------
# quiz_maker.py
# --------------------------------------------------
def add_quiz_maker_sheet(test_name, sheet_id, full_marks, paper_size="A4"):
    ws = get_worksheet("設定_小テスト一覧")
    ws.append_row([test_name, sheet_id, full_marks, paper_size])
    get_quiz_master_dict.clear()
    get_quiz_maker_sheets.clear()
    return True


def delete_quiz_maker_sheet(test_name):
    ws = get_worksheet("設定_小テスト一覧")
    cell = ws.find(test_name, in_column=1)
    if cell:
        ws.delete_rows(cell.row)
    get_quiz_master_dict.clear()
    get_quiz_maker_sheets.clear()


# --------------------------------------------------
# school_homework.py
# --------------------------------------------------
@st.cache_data(ttl=60, show_spinner=False)
def _cached_load_school_homework_data():
    max_retries = 5
    for attempt in range(max_retries):
        try:
            ws = get_worksheet("学校課題管理")
            data = ws.get_all_records()
            return pd.DataFrame(data)
        except Exception:
            if attempt < max_retries - 1:
                time.sleep(2 ** attempt)
            else:
                raise


def load_school_homework_data():
    """学校の課題データを全件取得"""
    try:
        return _cached_load_school_homework_data()
    except Exception as e:
        st.error(f"データ取得に失敗しました: {e}")
        return pd.DataFrame()


load_school_homework_data.clear = _cached_load_school_homework_data.clear


def update_homework_status(row_index, new_status):
    """課題のステータスを更新"""
    for attempt in range(3):
        try:
            ws = get_worksheet("学校課題管理")
            ws.update_cell(row_index, 9, new_status)
            load_school_homework_data.clear()
            return True
        except Exception:
            time.sleep(2)
    return False


def add_school_homework_multi(nendo, gakki, test_type, student_list, subject, task_list, deadline, memo):
    """複数人の生徒に対し、複数の課題を一括で登録する"""
    if not student_list or not task_list:
        return False, "生徒または課題が空です。"

    max_retries = 3
    now_str = get_jst_now()
    deadline_str = deadline.strftime("%Y-%m-%d") if hasattr(deadline, 'strftime') else str(deadline)

    rows_to_add = []
    for task in task_list:
        for student in student_list:
            rows_to_add.append([
                now_str, nendo, gakki, test_type, student,
                subject, task, deadline_str, "未着手", memo
            ])

    last_error = ""
    for attempt in range(max_retries):
        try:
            ws = get_worksheet("学校課題管理")
            ws.append_rows(rows_to_add, value_input_option="USER_ENTERED")
            load_school_homework_data.clear()
            return True, "成功"
        except Exception as e:
            last_error = str(e)
            time.sleep(2)

    return False, last_error


def update_school_homework_detail(row_idx, subject, task, deadline, memo):
    """登録済みの課題内容を上書き修正する（1回のAPI更新に集約）"""
    try:
        ws = get_worksheet("学校課題管理")
        headers = ws.row_values(1)
        col_subj = headers.index("教科") + 1 if "教科" in headers else 2
        col_task = headers.index("課題内容") + 1 if "課題内容" in headers else 3
        col_dead = headers.index("提出期限") + 1 if "提出期限" in headers else 4
        col_memo = headers.index("メモ") + 1 if "メモ" in headers else 6

        date_str = deadline.strftime("%Y/%m/%d") if hasattr(deadline, 'strftime') else deadline
        cells = [
            gspread.Cell(row=row_idx, col=col_subj, value=subject),
            gspread.Cell(row=row_idx, col=col_task, value=task),
            gspread.Cell(row=row_idx, col=col_dead, value=date_str),
            gspread.Cell(row=row_idx, col=col_memo, value=memo)
        ]
        ws.update_cells(cells)
        load_school_homework_data.clear()
        return True
    except Exception as e:
        print(f"課題詳細の更新エラー: {e}")
        return False


def save_school_work_progress_logs(rows):
    """学校ワークの進捗ログを一括保存する"""
    if not rows:
        return True
    try:
        ws = get_worksheet("学校ワーク進捗ログ")
        ws.append_rows(rows, value_input_option="USER_ENTERED")
        return True
    except Exception as e:
        print(f"学校ワーク進捗ログ保存エラー: {e}")
        return False


@st.cache_data(ttl=3600, show_spinner=False)
def _cached_get_textbook_page_master():
    ws = get_worksheet("テキスト情報一覧")
    data = ws.get_all_records()
    df = pd.DataFrame(data)

    req_cols = ["テキスト", "章", "開始ページ", "終了ページ"]
    for col in req_cols:
        if col not in df.columns:
            print(f"テキスト情報一覧に {col} 列がありません")
            return {}

    result = {}
    for _, row in df.iterrows():
        t_name = str(row["テキスト"]).strip()
        if not t_name:
            continue
        try:
            s_page = int(float(row["開始ページ"]))
            e_page = int(float(row["終了ページ"]))
        except ValueError:
            continue

        if t_name not in result:
            result[t_name] = []

        unit_name = str(row["単元名"]).strip() if "単元名" in df.columns else ""
        result[t_name].append({
            "chapter": str(row["章"]).strip(),
            "unit_name": unit_name,
            "start": s_page,
            "end": e_page
        })
    return result


def get_textbook_page_master():
    """テキスト情報一覧から章ごとの開始・終了ページを取得する"""
    try:
        return _cached_get_textbook_page_master()
    except Exception as e:
        print(f"テキスト情報一覧マスタ取得エラー: {e}")
        return {}


get_textbook_page_master.clear = _cached_get_textbook_page_master.clear


@st.cache_data(ttl=60, show_spinner=False)
def _cached_load_school_work_logs():
    ws = get_worksheet("学校ワーク進捗ログ")
    data = ws.get_all_records()
    return pd.DataFrame(data)


def load_school_work_logs():
    """学校ワーク進捗ログを全件取得"""
    try:
        return _cached_load_school_work_logs()
    except Exception as e:
        print(f"学校ワーク進捗ログ取得エラー: {e}")
        return pd.DataFrame()


load_school_work_logs.clear = _cached_load_school_work_logs.clear


# --------------------------------------------------
# search_page.py
# --------------------------------------------------
def delete_specific_log(student_id, student_name, date_str, period, advice_text=""):
    """特定の授業ログを削除する"""
    worksheet = get_worksheet("授業ログ統合")
    all_values = worksheet.get_all_values()
    if len(all_values) <= 1:
        return False

    for i in range(len(all_values) - 1, 0, -1):
        row = all_values[i]
        if len(row) < 11:
            continue
        r_date = str(row[0])
        r_id = str(row[1])
        r_period = str(row[9])
        r_advice = str(row[10])

        if date_str in r_date and r_id == str(student_id) and r_period == period:
            if advice_text == "" or advice_text == r_advice:
                worksheet.delete_rows(i + 1)
                get_all_logs.clear()
                return True
    return False


# --------------------------------------------------
# message_sender.py
# --------------------------------------------------
def save_message(sender_id, receiver_id, message):
    """メッセージを「連絡_メッセージ」シートに保存する"""
    try:
        ws = get_worksheet("連絡_メッセージ")
        now = get_jst_now()
        ws.append_row([now, sender_id, receiver_id, message, "未読"])
        get_my_messages.clear()
        return True
    except Exception as e:
        st.error(f"メッセージの保存に失敗しました: {e}")
        return False


def get_sent_messages(sender_id):
    """自分（sender_id）が送信したメッセージ履歴を取得する"""
    try:
        ws = get_worksheet("連絡_メッセージ")
        all_vals = ws.get_all_values()

        sent_msgs = []
        target_id = str(sender_id).strip().lower()
        for row in all_vals[1:]:
            if len(row) >= 2 and str(row[1]).strip().lower() == target_id:
                sent_msgs.append({
                    "送信日時": row[0],
                    "送信者ID": row[1],
                    "受信者ID": row[2] if len(row) >= 3 else "",
                    "メッセージ内容": row[3] if len(row) >= 4 else "",
                    "状態": row[4] if len(row) >= 5 else "未読"
                })
        return sorted(sent_msgs, key=lambda x: x['送信日時'], reverse=True)
    except Exception:
        return []


# --------------------------------------------------
# line_report.py
# --------------------------------------------------
def get_sent_list(date_str):
    """特定の日の送信済み生徒IDリストを取得する"""
    try:
        try:
            ws = get_worksheet("送信済み履歴")
        except gspread.exceptions.WorksheetNotFound:
            ws = _get_or_create_worksheet("送信済み履歴", rows=1000, cols=2)
            ws.update(values=[["日付", "生徒ID"]], range_name="A1:B1")
            return []

        records = ws.get_all_records()
        return [str(r["生徒ID"]) for r in records if str(r["日付"]) == date_str]
    except Exception:
        return []


def update_sent_flag(date_str, student_id, is_sent):
    """送信済みフラグをスプレッドシートに保存/削除する"""
    try:
        ws = get_worksheet("送信済み履歴")
        records = ws.get_all_records()

        row_idx = None
        for i, r in enumerate(records):
            if str(r["日付"]) == date_str and str(r["生徒ID"]) == str(student_id):
                row_idx = i + 2
                break

        if is_sent and not row_idx:
            ws.append_row([date_str, str(student_id)])
        elif not is_sent and row_idx:
            ws.delete_rows(row_idx)
        return True
    except Exception:
        return False


def save_parent_reply(date_str, student_id, student_name, teacher_name, reaction_type, reply_text):
    """保護者からのLINE返信やリアクションを記録する"""
    try:
        headers = ["記録日時", "授業日", "生徒ID", "生徒名", "担当講師", "リアクション種別", "返信メモ"]
        try:
            ws = get_worksheet("保護者返信履歴")
        except gspread.exceptions.WorksheetNotFound:
            ws = _get_or_create_worksheet("保護者返信履歴", rows=2000, cols=10)
            ws.update(values=[headers], range_name="A1:G1")

        if not ws.row_values(1):
            ws.update(values=[headers], range_name="A1:G1")

        jst = timezone(timedelta(hours=9), 'JST')
        now_str = datetime.now(jst).strftime("%Y/%m/%d %H:%M:%S")
        ws.append_row([now_str, date_str, str(student_id), student_name, teacher_name, reaction_type, reply_text])
        load_parent_reply_data.clear()
        return True
    except Exception:
        return False


@st.cache_data(ttl=60, show_spinner=False)
def _cached_load_parent_reply_data():
    ws = get_worksheet("保護者返信履歴")
    return pd.DataFrame(ws.get_all_records())


def load_parent_reply_data():
    """保護者からの返信・リアクション履歴をすべて取得する"""
    try:
        return _cached_load_parent_reply_data()
    except Exception:
        return pd.DataFrame()


load_parent_reply_data.clear = _cached_load_parent_reply_data.clear


# --------------------------------------------------
# plan_management.py
# --------------------------------------------------
def save_learning_plan(student_id, student_name, plan_type, plan_details):
    """年間・月間・週間・授業フローの計画データを「生徒学習計画」シートに保存する"""
    try:
        sheet_name = "生徒学習計画"
        try:
            worksheet = get_worksheet(sheet_name)
        except gspread.exceptions.WorksheetNotFound:
            worksheet = _get_or_create_worksheet(sheet_name, rows=1000, cols=10)
            worksheet.append_row(["更新日時", "生徒ID", "生徒名", "計画の種類", "計画データ詳細"])

        jst = timezone(timedelta(hours=9), 'JST')
        now_str = datetime.now(jst).strftime("%Y/%m/%d %H:%M:%S")
        worksheet.append_row(
            [now_str, student_id, student_name, plan_type, plan_details],
            value_input_option="RAW"
        )
        return True
    except Exception as e:
        st.error(f"🚨 学習計画の保存でエラーが発生しました: {e}")
        return False


# --------------------------------------------------
# textbook_manager.py
# --------------------------------------------------
@st.cache_data(ttl=3600, show_spinner=False)
def _cached_get_textbook_master_raw():
    ws = get_worksheet("テキスト情報一覧")
    records = ws.get_all_records(numericise_ignore=["all"])
    return pd.DataFrame(records)


def get_textbook_master_raw():
    """テキスト情報一覧の生データ（DataFrame）を取得する"""
    try:
        return _cached_get_textbook_master_raw()
    except Exception as e:
        print(f"テキスト情報一覧の生データ取得エラー: {e}")
        return pd.DataFrame()


get_textbook_master_raw.clear = _cached_get_textbook_master_raw.clear


def update_textbook_master_bulk(df_new):
    """テキスト情報一覧を丸ごと上書き更新する"""
    try:
        ws = get_worksheet("テキスト情報一覧")
        ws.clear()

        header = df_new.columns.values.tolist()
        values = df_new.fillna("").values.tolist()
        data_to_write = [header] + values

        ws.update(values=data_to_write, range_name="A1", value_input_option="USER_ENTERED")

        get_textbook_master_raw.clear()
        get_textbook_master.clear()
        get_textbook_page_master.clear()
        return True
    except Exception as e:
        print(f"テキスト情報一覧の一括更新エラー: {e}")
        return False


# --------------------------------------------------
# my_salary.py
# --------------------------------------------------
@st.cache_data(ttl=600, show_spinner=False)
def _cached_load_published_salary():
    ws = get_worksheet("公開給与")
    return pd.DataFrame(ws.get_all_records())


def load_published_salary():
    """先生用のページで公開済みの給与データを読み込む"""
    try:
        return _cached_load_published_salary()
    except Exception:
        st.error("⚠️ 給与データの読み込みに失敗しました。スプレッドシートのIDや共有設定を確認してください。")
        return pd.DataFrame()


load_published_salary.clear = _cached_load_published_salary.clear


# --------------------------------------------------
# account_manager.py
# --------------------------------------------------
def add_new_account(user_id, password, teacher_name, role):
    """新しいアカウントをスプレッドシートに追加する"""
    try:
        ws = get_worksheet("設定_アカウント")
        ws.append_row([user_id, password, teacher_name, role])
        return True
    except Exception as e:
        st.error(f"🚨 アカウントの保存に失敗しました: {e}")
        return False


def delete_account(user_id):
    """指定されたユーザーIDのスプレッドシート行を削除する"""
    try:
        ws = get_worksheet("設定_アカウント")
        try:
            cell = ws.find(user_id, in_column=1)
            ws.delete_rows(cell.row)
            return True
        except gspread.exceptions.CellNotFound:
            print(f"ユーザーID '{user_id}' が見つかりませんでした。")
            return False
    except Exception as e:
        print(f"アカウント削除エラー: {e}")
        return False


def update_account_role(user_id, new_role):
    """指定したユーザーIDの権限（role）を更新する"""
    try:
        ws = get_worksheet("設定_アカウント")
        all_values = ws.get_all_values()
        if len(all_values) <= 1:
            return False

        header = all_values[0]
        try:
            id_idx = header.index("ID")
            role_idx = header.index("権限")
        except ValueError:
            print("列名が見つかりません。「ID」または「権限」の列が存在するか確認してください。")
            return False

        for i in range(1, len(all_values)):
            if str(all_values[i][id_idx]) == str(user_id):
                ws.update_cell(i + 1, role_idx + 1, new_role)
                return True
        return False
    except Exception as e:
        print(f"アカウント権限更新エラー: {e}")
        return False


# --------------------------------------------------
# tuition_dashboard.py
# --------------------------------------------------
@st.cache_data(ttl=3600)
def load_billing_data(year_month):
    """指定した年月の請求データを取得する"""
    try:
        worksheet = get_worksheet("請求管理")
    except gspread.exceptions.WorksheetNotFound:
        return pd.DataFrame()

    records = worksheet.get_all_records()
    df = pd.DataFrame(records)

    if not df.empty and '年月' in df.columns:
        ym_no_zero = year_month.replace("年0", "年")
        return df[(df['年月'] == year_month) | (df['年月'] == ym_no_zero)]
    return pd.DataFrame()


def save_billing_data(year_month, edited_df):
    """請求データを保存（上書き）する"""
    worksheet = get_worksheet("請求管理")
    all_data = worksheet.get_all_records()
    df_all = pd.DataFrame(all_data)

    edited_df = edited_df.copy()
    edited_df.insert(0, '年月', year_month)

    if not df_all.empty and '年月' in df_all.columns:
        df_keep = df_all[df_all['年月'] != year_month]
        df_final = pd.concat([df_keep, edited_df], ignore_index=True)
    else:
        df_final = edited_df

    df_final = df_final.fillna("")
    worksheet.clear()
    worksheet.update(values=[df_final.columns.values.tolist()] + df_final.values.tolist(), range_name="A1")
    load_billing_data.clear()
    return True


def load_price_master():
    """料金マスタを読み込み、データの型を整えて取得する"""
    ws = get_worksheet("料金マスタ")
    df = pd.DataFrame(ws.get_all_records())

    if not df.empty:
        if '学年' in df.columns:
            df['学年'] = df['学年'].astype(str).str.strip()
        for col in ['コマ数', '料金', '追加単価']:
            if col in df.columns:
                df[col] = pd.to_numeric(df[col], errors='coerce').fillna(0)
            else:
                df[col] = 0
    return df


def save_monthly_total(month_str, total_amount):
    """月別の合計請求額を専用シートに保存する"""
    try:
        try:
            ws = get_worksheet("月別売上推移")
        except gspread.exceptions.WorksheetNotFound:
            ws = _get_or_create_worksheet("月別売上推移", rows=100, cols=2)
            ws.update(values=[["年月", "合計請求額"]], range_name="A1:B1")

        records = ws.get_all_records()
        cell_row = None
        for i, row in enumerate(records):
            if str(row.get("年月")) == month_str:
                cell_row = i + 2
                break

        if cell_row:
            ws.update_cell(cell_row, 2, total_amount)
        else:
            ws.append_row([month_str, total_amount])
        return True
    except Exception as e:
        print(f"売上保存エラー: {e}")
        return False


def load_monthly_totals():
    """月別売上推移データを取得する"""
    try:
        ws = get_worksheet("月別売上推移")
        return pd.DataFrame(ws.get_all_records())
    except Exception:
        return pd.DataFrame()


# --------------------------------------------------
# salary_dashboard.py
# --------------------------------------------------
def load_instructor_master():
    """スプレッドシートの「講師マスタ」シートのデータを読み込む"""
    try:
        ws = get_worksheet("講師マスタ")
        return pd.DataFrame(ws.get_all_records())
    except Exception as e:
        print(f"講師マスタ読み込みエラー: {e}")
        return pd.DataFrame(columns=["講師名", "1:1単価", "1:2単価", "1:3単価", "交通費", "役職手当"])


def update_instructor_master(df_updated):
    """画面上で編集されたデータフレームを「講師マスタ」シートに全体上書き保存する"""
    try:
        ws = get_worksheet("講師マスタ")
        ws.clear()
        data_to_write = [df_updated.columns.tolist()] + df_updated.fillna("").values.tolist()
        ws.update(values=data_to_write, range_name="A1")
        get_all_teacher_names.clear()
    except Exception as e:
        print(f"講師マスタ更新エラー: {e}")


def publish_salary_data(year_month, df_summary):
    """計算済みの給与データを「公開給与」シートに保存（上書き）する"""
    try:
        worksheet = _get_or_create_worksheet("公開給与", rows=100, cols=20)
        all_data = worksheet.get_all_records()
        df_all = pd.DataFrame(all_data)

        df_to_save = df_summary.copy()
        if '年月' in df_to_save.columns:
            df_to_save = df_to_save.drop(columns=['年月'])
        df_to_save.insert(0, '年月', year_month)

        if not df_all.empty and '年月' in df_all.columns:
            df_keep = df_all[df_all['年月'] != year_month]
            df_final = pd.concat([df_keep, df_to_save], ignore_index=True)
        else:
            df_final = df_to_save

        df_final = df_final.fillna("")
        if df_final.empty:
            return False

        worksheet.clear()
        data_to_upload = [df_final.columns.values.tolist()] + df_final.values.tolist()
        worksheet.update(values=data_to_upload, range_name="A1")
        load_published_salary.clear()
        return True
    except Exception as e:
        print(f"給与公開エラー詳細: {e}")
        return False


def load_salary_data(month):
    """「公開給与」シートから指定された年月の給与データだけを取得する"""
    try:
        try:
            worksheet = get_worksheet("公開給与")
        except gspread.exceptions.WorksheetNotFound:
            return pd.DataFrame()

        all_data = worksheet.get_all_records()
        if not all_data:
            return pd.DataFrame()

        df_all = pd.DataFrame(all_data)
        if '年月' in df_all.columns:
            return df_all[df_all['年月'] == month].copy()
        return pd.DataFrame()
    except Exception as e:
        print(f"給与データ読み込みエラー: {e}")
        return pd.DataFrame()


# --------------------------------------------------
# profit_loss_dashboard.py
# --------------------------------------------------
def load_fixed_costs():
    """固定費（家賃など）を読み込む"""
    try:
        worksheet = get_worksheet("固定費設定")
    except gspread.exceptions.WorksheetNotFound:
        return pd.DataFrame(columns=["項目", "金額"])
    return pd.DataFrame(worksheet.get_all_records())


def update_fixed_costs_in_sheet(updated_df):
    """固定費設定シートを上書き更新する"""
    try:
        ws = _get_or_create_worksheet("固定費設定", rows=100, cols=2)
        ws.clear()
        if not updated_df.empty:
            data = [["項目", "金額"]] + updated_df.fillna("").values.tolist()
            ws.update(values=data, range_name="A1")
        else:
            ws.update(values=[["項目", "金額"]], range_name="A1:B1")
        return True
    except Exception as e:
        print(f"固定費の更新エラー: {e}")
        return False


# --------------------------------------------------
# shift_management.py
# --------------------------------------------------
def _get_shift_sheet_name(target_type):
    if target_type == "講師":
        return "データ_講師シフト_講習"
    return "データ_生徒シフト_講習"


def load_shift_records(target_type, member_name, start_date):
    """特定のメンバー＆指定された1週間分のシフトデータを取得"""
    df_all = load_all_shifts(target_type)
    if df_all.empty:
        return pd.DataFrame()

    name_col = f"{target_type}名"
    if name_col not in df_all.columns:
        return pd.DataFrame()

    df_filtered = df_all[df_all[name_col] == member_name].copy()
    date_list = [(start_date + timedelta(days=i)).strftime("%Y/%m/%d") for i in range(7)]
    if "日付" in df_filtered.columns:
        df_filtered = df_filtered[df_filtered["日付"].isin(date_list)]
    return df_filtered


def save_shift_records(target_type, member_name, edited_df):
    """UIで編集された1週間分のシフトをスプレッドシートに保存（上書き・追加）する"""
    sheet_name = _get_shift_sheet_name(target_type)
    worksheet = get_worksheet(sheet_name)

    all_data = worksheet.get_all_values()
    headers = all_data[0] if all_data else []
    df_all = pd.DataFrame(all_data[1:], columns=headers) if len(all_data) > 1 else pd.DataFrame(columns=headers)

    name_col = "講師名" if target_type == "講師" else "生徒名"
    records_to_save = edited_df.copy()
    records_to_save[name_col] = member_name
    dates_to_update = records_to_save["日付"].tolist()

    if not df_all.empty and name_col in df_all.columns and "日付" in df_all.columns:
        mask = (df_all[name_col] == member_name) & (df_all["日付"].isin(dates_to_update))
        df_kept = df_all[~mask].copy()
    else:
        df_kept = pd.DataFrame(columns=headers)

    for col in headers:
        if col not in records_to_save.columns:
            records_to_save[col] = ""
    records_to_save = records_to_save[headers]

    df_final = pd.concat([df_kept, records_to_save], ignore_index=True).fillna("")
    worksheet.clear()
    worksheet.update(values=[df_final.columns.values.tolist()] + df_final.values.tolist(), range_name="A1")
    load_all_shifts.clear()
    return True


@st.cache_data(ttl=600)
def load_contract_master():
    """講習契約マスタを読み込む"""
    ws = get_worksheet("設定_講習契約マスタ")
    all_values = ws.get_all_values()
    if not all_values or len(all_values) < 1:
        return pd.DataFrame()
    return pd.DataFrame(all_values[1:], columns=all_values[0])


def save_contract_master(df):
    """講習契約マスタを保存（一括上書き）する"""
    worksheet = get_worksheet("設定_講習契約マスタ")
    worksheet.clear()
    worksheet.update(values=[df.columns.values.tolist()] + df.fillna("").values.tolist(), range_name="A1")
    load_contract_master.clear()
    return True


@st.cache_data(ttl=60, show_spinner=False)
def _raw_load_lesson_schedule():
    ws = get_worksheet("データ_授業予定表")
    all_values = ws.get_all_values()
    if not all_values or len(all_values) < 1:
        return pd.DataFrame()
    return pd.DataFrame(all_values[1:], columns=all_values[0])


def load_lesson_schedule():
    from utils.api_guard import robust_api_call
    return robust_api_call(_raw_load_lesson_schedule, fallback_value=pd.DataFrame())


load_lesson_schedule.clear = _raw_load_lesson_schedule.clear


def save_lesson_schedule(df_new_lessons):
    """確定した授業予定を末尾に追加(Append)する"""
    ws = get_worksheet("データ_授業予定表")
    df_safe = df_new_lessons.fillna("").astype(str)
    values_to_append = df_safe.values.tolist()
    if values_to_append:
        ws.append_rows(values_to_append, value_input_option="USER_ENTERED")
        load_lesson_schedule.clear()
        return True
    return False


@st.cache_data(ttl=300, show_spinner=False)
def _raw_load_all_shifts(target_type):
    import datetime as _dt

    sheet_name = "データ_講師シフト_講習" if target_type == "講師" else "データ_生徒シフト_講習"
    ws = get_worksheet(sheet_name)
    all_values = ws.get_all_values()

    if not all_values or len(all_values) < 1:
        return pd.DataFrame()

    if target_type == "講師":
        if len(all_values) < 3:
            return pd.DataFrame()

        date_row = all_values[1]
        time_to_slot = {
            "9:30": "Aコマ", "11:10": "Bコマ", "13:10": "0コマ",
            "14:50": "1コマ", "16:40": "2コマ", "16:20": "2コマ",
            "18:20": "3コマ", "20:00": "4コマ"
        }
        current_year = _dt.date.today().year

        date_map = {}
        for col_idx in range(2, len(date_row)):
            raw_date = date_row[col_idx].strip()
            if not raw_date:
                continue
            match = re.search(r'(\d{1,2})/(\d{1,2})', raw_date)
            if match:
                m, d = int(match.group(1)), int(match.group(2))
                date_map[col_idx] = f"{current_year}/{m:02d}/{d:02d}"

        shift_data = {}
        current_name = ""
        for row in all_values[2:]:
            if len(row) < 2:
                continue
            raw_name = row[0].strip()
            if raw_name:
                if raw_name in ["社員", "M1", "M2", "B1", "B2", "B3", "B4", "B5"]:
                    continue
                current_name = raw_name.split('\n')[0].strip()
            if not current_name:
                continue

            time_str = row[1].strip()
            slot_name = time_to_slot.get(time_str)
            if not slot_name:
                continue

            for col_idx, date_str in date_map.items():
                if col_idx < len(row):
                    val = row[col_idx].strip()
                    if val in ["-", ""]:
                        val = ""
                    if date_str not in shift_data:
                        shift_data[date_str] = {}
                    if current_name not in shift_data[date_str]:
                        shift_data[date_str][current_name] = {
                            "日付": date_str, "曜日": "", f"{target_type}名": current_name,
                            "Aコマ": "", "Bコマ": "", "0コマ": "", "1コマ": "", "2コマ": "", "3コマ": "", "4コマ": ""
                        }
                    shift_data[date_str][current_name][slot_name] = val

        result_list = []
        days_of_week = ["月", "火", "水", "木", "金", "土", "日"]
        for date_str, name_dict in shift_data.items():
            y, m, d = map(int, date_str.split('/'))
            day_str = days_of_week[_dt.date(y, m, d).weekday()]
            for name, data in name_dict.items():
                data["曜日"] = day_str
                result_list.append(data)

        return pd.DataFrame(result_list)
    else:
        return pd.DataFrame(all_values[1:], columns=all_values[0])


def load_all_shifts(target_type):
    from utils.api_guard import robust_api_call
    return robust_api_call(lambda: _raw_load_all_shifts(target_type), fallback_value=pd.DataFrame())


load_all_shifts.clear = _raw_load_all_shifts.clear


def load_teacher_master():
    """設定_講師マスタから講師のスキルと優先度を取得する"""
    try:
        worksheet = get_worksheet("設定_講師マスタ")
    except gspread.exceptions.WorksheetNotFound:
        return pd.DataFrame()
    return pd.DataFrame(worksheet.get_all_records())


def save_teacher_master(df):
    """設定_講師マスタのデータを保存する"""
    try:
        ws = _get_or_create_worksheet("設定_講師マスタ", rows=100, cols=10)
        ws.clear()
        if not df.empty:
            data = [df.columns.values.tolist()] + df.fillna("").values.tolist()
            ws.update(values=data, range_name="A1")
        elif len(df.columns) > 0:
            ws.update(values=[df.columns.values.tolist()], range_name="A1")
        return True
    except Exception as e:
        print(f"講師マスタの更新エラー: {e}")
        return False


def load_compatibility_ng_master():
    """設定_相性NGマスタからNGペアのリストを取得する"""
    try:
        worksheet = get_worksheet("設定_相性NGマスタ")
    except gspread.exceptions.WorksheetNotFound:
        return pd.DataFrame()
    return pd.DataFrame(worksheet.get_all_records())


def save_compatibility_ng_master(df):
    """設定_相性NGマスタのデータを保存する"""
    try:
        ws = _get_or_create_worksheet("設定_相性NGマスタ", rows=100, cols=5)
        ws.clear()
        if not df.empty:
            data = [df.columns.values.tolist()] + df.fillna("").values.tolist()
            ws.update(values=data, range_name="A1")
        elif len(df.columns) > 0:
            ws.update(values=[df.columns.values.tolist()], range_name="A1")
        return True
    except Exception as e:
        print(f"相性NGマスタの更新エラー: {e}")
        return False


def load_nominated_teacher_master():
    """設定_指名講師マスタからデータを取得する"""
    try:
        worksheet = get_worksheet("設定_指名講師マスタ")
    except gspread.exceptions.WorksheetNotFound:
        return pd.DataFrame()
    return pd.DataFrame(worksheet.get_all_records())


def save_nominated_teacher_master(df):
    """設定_指名講師マスタのデータを保存する"""
    try:
        ws = _get_or_create_worksheet("設定_指名講師マスタ", rows=100, cols=5)
        ws.clear()
        if not df.empty:
            data = [df.columns.values.tolist()] + df.fillna("").values.tolist()
            ws.update(values=data, range_name="A1")
        elif len(df.columns) > 0:
            ws.update(values=[df.columns.values.tolist()], range_name="A1")
        return True
    except Exception as e:
        print(f"指名講師マスタの更新エラー: {e}")
        return False


def load_fixed_shift_master(target_type: str, member_name: str) -> pd.DataFrame:
    """指定されたメンバーの曜日ごとの固定シフトマスタを取得する"""
    try:
        sheet_name = "設定_講師固定シフト" if target_type == "講師" else "設定_生徒固定シフト"
        try:
            ws = get_worksheet(sheet_name)
        except gspread.exceptions.WorksheetNotFound:
            return pd.DataFrame()

        records = ws.get_all_records()
        if not records:
            return pd.DataFrame()

        df_all = pd.DataFrame(records)
        if "名前" in df_all.columns:
            return df_all[df_all["名前"] == member_name].copy()
        print(f"⚠️ {sheet_name} に '名前' 列が見つかりません。")
        return pd.DataFrame()
    except Exception as e:
        print(f"固定シフトマスタの読み込みエラー: {e}")
        return pd.DataFrame()


def save_fixed_shift_master(target_type: str, member_name: str, edited_df: pd.DataFrame) -> bool:
    """設定_講師固定シフト または 設定_生徒固定シフト のデータを上書き保存する"""
    try:
        sheet_name = "設定_講師固定シフト" if target_type == "講師" else "設定_生徒固定シフト"
        ws = _get_or_create_worksheet(sheet_name, rows=100, cols=10)

        records = ws.get_all_records()
        if records:
            df_all = pd.DataFrame(records)
        else:
            df_all = pd.DataFrame(columns=["名前", "曜日", "Aコマ", "Bコマ", "0コマ", "1コマ", "2コマ", "3コマ", "4コマ"])

        if not df_all.empty and "名前" in df_all.columns:
            df_all = df_all[df_all["名前"] != member_name]

        new_data = edited_df.copy()
        new_data.insert(0, "名前", member_name)

        slots = ["Aコマ", "Bコマ", "0コマ", "1コマ", "2コマ", "3コマ", "4コマ"]
        mask = new_data[slots].apply(lambda x: x != "").any(axis=1)
        new_data = new_data[mask]

        df_final = pd.concat([df_all, new_data], ignore_index=True).fillna("")

        ws.clear()
        if not df_final.empty:
            data = [df_final.columns.values.tolist()] + df_final.values.tolist()
            ws.update(values=data, range_name="A1")
        else:
            ws.update(values=[["名前", "曜日", "Aコマ", "Bコマ", "0コマ", "1コマ", "2コマ", "3コマ", "4コマ"]], range_name="A1")
        return True
    except Exception as e:
        print(f"固定シフトマスタの更新エラー: {e}")
        return False