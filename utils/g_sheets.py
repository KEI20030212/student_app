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
import pickle
import altair as alt # 座標グラフを描くための魔法の絵の具
import threading
import random

def get_jst_now():
    """現在時刻を日本時間(JST)で取得する"""
    jst = datetime.timezone(datetime.timedelta(hours=9), 'JST')
    
    # 🌟 ポイント： datetime.datetime.now(...) と2回重ねる！
    return datetime.datetime.now(jst).strftime('%Y-%m-%d %H:%M:%S')
# --------------------------------------------------
# ⚙️ 設定（デザインとファイル連携）
# --------------------------------------------------
SPREADSHEET_ID = '1fEyisztEGteS22kF1lUlsXiwjmMh1cR7MiXU6aDiZEA'
@st.cache_resource
def get_gc_client():
    scopes = ['https://www.googleapis.com/auth/spreadsheets', 'https://www.googleapis.com/auth/drive']
    
    secret_dict = json.loads(st.secrets["gcp_service_account_json"])
    credentials = Credentials.from_service_account_info(secret_dict, scopes=scopes)
    return gspread.authorize(credentials)

#改良版コード
#汎用
@st.cache_data(ttl=600, show_spinner=False) # 10分間キャッシュ
def get_all_logs():
    gc = get_gc_client()
    sh = gc.open_by_key(SPREADSHEET_ID)
    ws = sh.worksheet("授業ログ統合")
    data = ws.get_all_records()
    return pd.DataFrame(data)

def get_student_logs(student_name):
    df = get_all_logs()
    if df.empty:
        return df
    student_df = df[df["名前"] == student_name]
    return student_df

def ensure_global_sheets(sh):
    titles = [ws.title for ws in sh.worksheets()]
    if "設定_掲示板" not in titles:
        ws = sh.add_worksheet(title="設定_掲示板", rows="10", cols="2")
        ws.update_cell(1, 1, "ここに先生たちへの連絡事項を入力してください。")
    if "成績_定期テスト" not in titles:
        ws = sh.add_worksheet(title="成績_定期テスト", rows="1000", cols="15")
        ws.append_row(['日時', '生徒名', 'テスト種別', '英語', '数学', '国語', '理科', '社会', '総合', '偏差値', '保体', '技術', '家庭', '音楽', '9科総合'])
    if "設定_小テスト一覧" not in titles:
        ws = sh.add_worksheet(title="設定_小テスト一覧", rows="100", cols="2")
        ws.append_row(['テスト名', 'スプレッドシートID'])
    if "設定_生徒情報" not in titles:
        ws = sh.add_worksheet(title="設定_生徒情報", rows="100", cols="7")
        ws.append_row(['生徒名', '学年', '学校名', '志望校・目的', '受講科目', '能力', 'やる気'])

def _raw_get_student_master():
    """
    【裏方専用】Googleスプレッドシートから直接データを取得する（生通信）
    ※この関数は外から直接呼ばない
    """
    gc = get_gc_client()
    sh = gc.open_by_key(SPREADSHEET_ID)
    ws = sh.worksheet("設定_生徒情報")
    return pd.DataFrame(ws.get_all_records(numericise_ignore=["all"]))

@st.cache_data(ttl=600, show_spinner=False)
def get_student_master():
    """
    【全画面からの窓口】
    ここで robust_api_call を使って安全に通信し、成功した結果だけを10分間キャッシュする最強の盾！
    """
    from utils.api_guard import robust_api_call
    import pandas as pd
    
    # 生通信関数を robust_api_call で守りながら実行
    return robust_api_call(_raw_get_student_master, fallback_value=pd.DataFrame())

@st.cache_data(ttl=60)
def get_student_info(student_name):#「特定の生徒1人だけの詳細情報」が欲しいときに使う
    gc = get_gc_client()
    sh = gc.open_by_key(SPREADSHEET_ID)
    ws = sh.worksheet("設定_生徒情報")
    records = ws.get_all_records()
    for r in records:
        if r.get('生徒名') == str(student_name):
            return r
    return {}

#app.py
@st.cache_data(ttl=3600, show_spinner=False)
def _cached_load_system_settings():
    gc = get_gc_client()
    sh = gc.open_by_key(SPREADSHEET_ID)
    try:
        ws = sh.worksheet("設定_システム")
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
    """
    初回セットアップなどで入力されたシステム設定を保存する
    ※既存のデータを消さずに、下に追加（append）していきます。
    フォーマット: [校舎ナンバー, 教室長名, 校舎, 頭文字ID]
    """
    try:
        gc = get_gc_client()
        sh = gc.open_by_key(SPREADSHEET_ID)
        
        try:
            ws = sh.worksheet("設定_システム")
            records = ws.get_all_values()
            
            # 既存の最大の校舎ナンバーを探す
            max_num = 0
            for row in records[1:]:
                if len(row) > 0 and str(row[0]).isdigit():
                    max_num = max(max_num, int(row[0]))
            next_num = max_num + 1
            
        except:
            ws = sh.add_worksheet(title="設定_システム", rows="100", cols="10")
            # 最初の1回目だけヘッダーを作る
            ws.append_row(["校舎ナンバー", "教室長名", "校舎", "頭文字ID"])
            next_num = 1
            
        # 入力されたカンマ区切りの文字列をバラして、それぞれの校舎ごとに1行ずつ追加する
        branches = [b.strip() for b in str(branch_name).split(',')]
        
        for b in branches:
            if ":" in b:
                name, prefix = b.split(":")
                # 下に1行追加 (ナンバーを自動採番して割り当て)
                ws.append_row([str(next_num), manager_name, name.strip(), prefix.strip()])
                next_num += 1
        
        # ログインできるようにアカウントシートにも管理者として追加
        try:
            acc_ws = sh.worksheet("設定_アカウント")
            acc_ws.append_row(["admin", "admin123", manager_name, "admin"])
        except:
            pass # アカウントシートが無ければスルー
            
        return True
    except Exception as e:
        print(f"システム設定保存エラー: {e}")
        return False

#home.py
@st.cache_data(ttl=120)
def load_board_message():
    """掲示板のメッセージと更新日時を取得する"""
    gc = get_gc_client()
    for attempt in range(3):
        try:
            sh = gc.open_by_key(SPREADSHEET_ID)
            try:
                ws = sh.worksheet("設定_掲示板")
            except gspread.exceptions.WorksheetNotFound: 
                ws = sh.add_worksheet(title="設定_掲示板", rows="10", cols="2")
                ws.update_cell(1, 1, "メッセージ")
                ws.update_cell(1, 2, "更新日時")
                ws.update_cell(2, 1, "本日の連絡事項はありません。")
                ws.update_cell(2, 2, "---")
            
            row2_values = ws.row_values(2)
            val = row2_values[0] if len(row2_values) > 0 else "本日の連絡事項はありません。"
            updated_at = row2_values[1] if len(row2_values) > 1 else "---"
            
            val = val if val else "本日の連絡事項はありません。"
            updated_at = updated_at if updated_at else "---"
            
            return {"message": val, "updated_at": updated_at}
            
        except gspread.exceptions.APIError:
            if attempt < 2:
                time.sleep(2)
            else:
                return {
                    "message": "⚠️ 現在システムが混み合っています。数分待ってから画面を更新（リロード）してください。",
                    "updated_at": "---"
                }

def save_board_message(message):
    """掲示板のメッセージと更新日時を保存する（日本時間対応）"""
    gc = get_gc_client()
    sh = gc.open_by_key(SPREADSHEET_ID)
    try:
        ws = sh.worksheet("設定_掲示板")
    except:
        ws = sh.add_worksheet(title="設定_掲示板", rows="10", cols="2")
        ws.update_cell(1, 1, "メッセージ")
        ws.update_cell(1, 2, "更新日時")
        
    # 🌟 提示していただいたロジックを綺麗に組み込みました！
    jst = timezone(timedelta(hours=9), 'JST')
    now_str = datetime.now(jst).strftime("%Y/%m/%d %H:%M:%S")
        
    ws.update_cell(2, 1, message)
    ws.update_cell(2, 2, now_str)  # B2セルに日本時間のタイムスタンプを書き込み
    st.cache_data.clear()

@st.cache_data(ttl=60)
def get_my_messages(receiver_id):
    """自分（receiver_id）宛てのメッセージを取得する"""
    try:
        gc = get_gc_client()
        sh = gc.open_by_key(SPREADSHEET_ID)
        ws = sh.worksheet("連絡_メッセージ")
        all_vals = ws.get_all_values()
        
        my_msgs = []
        target_id = str(receiver_id).strip().lower()
        
        for row in all_vals[1:]: # ヘッダーを飛ばす
            if len(row) >= 3 and str(row[2]).strip().lower() == target_id:
                my_msgs.append({
                    "送信日時": row[0],
                    "送信者ID": row[1],
                    "受信者ID": row[2],
                    "メッセージ内容": row[3],
                    "状態": row[4] if len(row) >= 5 else "未読" # 🌟 5列目を取得！
                })
        # 新しい順に並び替え
        return sorted(my_msgs, key=lambda x: x['送信日時'], reverse=True)
    except Exception as e:
        return []

def get_all_accounts(force_refresh=False):
    """設定_アカウントシートからIDとパスワードのリストを取得"""
    import streamlit as st
    
    # ① 強制リフレッシュの指示が出た時、またはまだ記憶がない時だけ読みに行く
    if force_refresh or 'all_accounts' not in st.session_state:
        gc = get_gc_client() 
        sh = gc.open_by_key(SPREADSHEET_ID) 
        
        try:
            ws = sh.worksheet("設定_アカウント")
            records = ws.get_all_records(numericise_ignore=["all"])
            
            # IDをキーにした辞書に変換します
            accounts = {}
            for row in records:
                if row.get('ID'):
                    accounts[str(row['ID'])] = row
                    
            # ② 【重要】ここで、取得したデータをStreamlitの脳内に保存する！
            st.session_state['all_accounts'] = accounts
            
        except Exception as e:
            st.error("アカウントシートの読み込みに失敗しました。")
            return {}

    # ③ もし記憶があればそれをそのまま返すし、新しく取得した場合もそれを返す
    return st.session_state['all_accounts']

def mark_messages_as_read(receiver_id):
    """自分が受信者のメッセージを「既読」に書き換える関数"""
    try:
        gc = get_gc_client()
        sh = gc.open_by_key(SPREADSHEET_ID)
        ws = sh.worksheet("連絡_メッセージ")
        
        # シートの全データを一括で取得（高速化のため）
        all_values = ws.get_all_values()
        target_receiver = str(receiver_id).strip().lower()
        
        # 2行目から順番にチェック（1行目はヘッダーなので飛ばす）
        for i, row in enumerate(all_values):
            if i == 0:
                continue
            
            # 列の数が足りない場合（空行など）のエラーを防止
            if len(row) < 3:
                continue
                
            # C列(インデックス2)が受信者ID、E列(インデックス4)が状態
            sheet_receiver = str(row[2]).strip().lower()
            status = str(row[4]).strip() if len(row) >= 5 else ""
            
            # 「自分宛て」かつ「既読以外（未読やFalseなど）」の場合
            if sheet_receiver == target_receiver and status != "既読":
                # i は0始まり、スプレッドシートの行は1始まりなので「i + 1」
                # E列は5番目の列なので「5」を指定して「既読」に上書き
                ws.update_cell(i + 1, 5, "既読")
                
    except Exception as e:
        print(f"既読処理に失敗しました: {e}")

@st.cache_data(ttl=600, show_spinner=False)
def load_transfer_requests(sheet_id):
    """Googleフォームからの振替申請データ（別スプレッドシート）を指定したIDから取得する"""
    try:
        import gspread
        import pandas as pd
        gc = get_gc_client()
        # 🌟 修正：固定のIDではなく、呼び出し時に渡された「sheet_id」を開くように変更
        sh = gc.open_by_key(sheet_id)
        ws = sh.worksheet("フォームの回答 1")
        records = ws.get_all_records()
        return pd.DataFrame(records)
    except Exception as e:
        print(f"振替申請データ取得エラー: {e}")
        import pandas as pd
        return pd.DataFrame()

#student_details.py
def update_student_info(student_id, name, grade, school, target, subjects, ability, motivation, naishin, dev_score, hw_rate, exam_status="未設定", school_type="未設定", contract_course="", student_type="", parent_email=""):
    
    gc = get_gc_client() 
    sh = gc.open_by_key(SPREADSHEET_ID)
    ws = sh.worksheet("設定_生徒情報")
    
    all_data = ws.get_all_values()
    header = all_data[0]
    
    # 🌟 変更：契約コースの列がなければ自動で作るように追加
    required_cols = ['内申点', '最新偏差値', '宿題履行率', '受験区分', '学校区分', '契約コース', 'タイプ', '保護者メールアドレス']
    for col in required_cols:
        if col not in header:
            ws.update_cell(1, len(header) + 1, col)
            header.append(col)

    row_index = -1
    for i, row in enumerate(all_data):
        if row[0] == str(student_id): 
            row_index = i + 1 
            break

    # 🌟 改善ポイント1: 既存のデータを取得しておく（他の列が消えるのを防ぐため）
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

    # 🌟 改善ポイント2: 辞書にない列（保護者の電話番号など）は既存データをそのまま残す
    row_to_save = []
    for i, col in enumerate(header):
        if col in row_dict:
            row_to_save.append(row_dict[col])
        else:
            # 既存のデータがあればそれを、なければ空白を入れる
            val = existing_row[i] if i < len(existing_row) else ""
            row_to_save.append(val)

    if row_index != -1:
        range_label = f"A{row_index}:{gspread.utils.rowcol_to_a1(row_index, len(header))}"
        ws.update(range_name=range_label, values=[row_to_save])
        print(f"ID:{student_id} のデータを更新しました。")
    else:
        ws.append_row(row_to_save)
        print(f"ID:{student_id} を新規登録しました。")
        
    import streamlit as st
    st.cache_data.clear()

def get_student_quiz_records(student_name):
    """
    スプレッドシートの「小テスト記録」シートから、指定した生徒の記録を取得する
    """
    try:
        gc = get_gc_client()
        sh = gc.open_by_key(SPREADSHEET_ID)
        worksheet = sh.worksheet("小テスト記録") 
        
        all_records = worksheet.get_all_values()
        quiz_records = []
        
        # 列の構成 (Pythonは0から数えます)
        # 0:日時, 1:名前, 2:テキスト, 3:単元, 4:点数, 5:ミス問題番号, 6:実施形態
        
        # 1行目（ヘッダー）を飛ばして2行目からループ
        for row in all_records[1:]:
            # データが5列以上あり、かつ「名前(row[1])」が選択した生徒と一致するかチェック
            if len(row) >= 5 and row[1] == student_name:
                
                # 「テキスト」と「単元」を組み合わせてテスト名にする（例: "英単語ターゲット_Unit1"）
                quiz_name = f"{row[2]}_{row[3]}" 
                score = row[4]
                
                quiz_records.append({"quiz_name": quiz_name, "score": score})
                
        return quiz_records
        
    except Exception as e:
        print(f"小テスト記録の読み込みエラー: {e}")
        return [] # エラー時は空のリストを返す

def batch_promote_students():
    """年に1回の魔法！全生徒の学年を1つ上げる関数"""
    gc = get_gc_client()
    sh = gc.open_by_key(SPREADSHEET_ID)
    ws = sh.worksheet("設定_生徒情報") # ※生徒情報が保存されているシート名を指定
    
    data = ws.get_all_values()
    if not data or len(data) < 2:
        return False, "データがありません"
        
    header = data[0]
    if "学年" not in header:
        return False, "「学年」列が見つかりません"
        
    grade_idx = header.index("学年")
    
    # 🌟 進級の変換ルール（辞書）
    promotion_map = {
        "小1": "小2", "小2": "小3", "小3": "小4", "小4": "小5", "小5": "小6", "小6": "中1",
        "中1": "中2", "中2": "中3", "中3": "高1",
        "高1": "高2", "高2": "高3", "高3": "卒業"
    }
    
    promoted_count = 0
    
    # ヘッダー（0行目）を飛ばして1行目から処理
    for row in data[1:]:
        if len(row) > grade_idx:
            current_grade = str(row[grade_idx]).strip()
            # ルールに合致する学年があれば書き換える
            if current_grade in promotion_map:
                row[grade_idx] = promotion_map[current_grade]
                promoted_count += 1
                
    if promoted_count > 0:
        # スプレッドシートを丸ごと上書きして一瞬で更新
        ws.update(values=data, range_name="A1")
        return True, f"{promoted_count}名の生徒を進級させました！"
    else:
        return True, "進級対象の生徒がいませんでした。"

def save_test_score(date, name, test_type, eng, math_score, jpn, sci, soc, 
                    dev_eng=None, dev_math=None, dev_jpn=None, dev_sci=None, dev_soc=None, 
                    dev_3=None, dev_5=None, # UIからはNoneが来ますが互換性のため残します
                    pe=None, tech=None, home=None, mus=None, art=None, is_naishin=False,
                    att_eng=None, att_math=None, att_jpn=None, att_sci=None, att_soc=None,
                    att_pe=None, att_gika=None, att_art=None, att_mus=None):
    
    gc = get_gc_client()
    sh = gc.open_by_key(SPREADSHEET_ID)
    ws = sh.worksheet("成績_定期テスト")
    
    header = ws.row_values(1)
    
    # 🌟 改善1：重複していた「偏差値_英語」などを削除し、スプレッドシートを綺麗に！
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
        for col_name in missing_cols:
            ws.update_cell(1, len(header) + 1, col_name)
            header.append(col_name)

    row_dict = {
        '日時': date.strftime("%Y/%m/%d"), '生徒名': name, 'テスト種別': test_type,
    }

    if is_naishin:
        # 🌟 UIのセレクトボックスの未選択 ("") を考慮し、値がなければ "-" を入れる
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
        # 🌟 改善3：合計点が誤って「0」になるのを防ぎ、未入力時は「-」にする
        scores_5 = [x for x in [eng, math_score, jpn, sci, soc] if x is not None]
        total_5 = sum(scores_5) if scores_5 else "-"
        
        scores_4 = [x for x in [pe, tech, home, mus, art] if x is not None]
        total_9 = (sum(scores_5) + sum(scores_4)) if (scores_5 and scores_4 and test_type == "期末テスト") else "-"

        # 🌟 改善2：偏差値の自動平均計算を追加！（これでグラフが表示されます）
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
            
            '偏差値_3科': dev_3_avg, # 🌟 自動計算した平均値を格納！
            '偏差値_5科': dev_5_avg, # 🌟 自動計算した平均値を格納！
            
            '保体': pe if pe is not None else "-", '技術': tech if tech is not None else "-",
            '家庭': home if home is not None else "-", '音楽': mus if mus is not None else "-",
            '美術': art if art is not None else "-", 
            '9科総合': total_9
        })
    
    row_to_append = [row_dict.get(col, "-") for col in header]
    ws.append_row(row_to_append)

def update_test_score_data(row_idx, date, name, test_type, eng, math_score, jpn, sci, soc, 
                    dev_eng=None, dev_math=None, dev_jpn=None, dev_sci=None, dev_soc=None, 
                    pe=None, tech=None, home=None, mus=None, art=None, is_naishin=False,
                    att_eng=None, att_math=None, att_jpn=None, att_sci=None, att_soc=None,
                    att_pe=None, att_gika=None, att_art=None, att_mus=None):
    """既存の成績データを上書き修正する関数"""
    gc = get_gc_client()
    sh = gc.open_by_key(SPREADSHEET_ID)
    ws = sh.worksheet("成績_定期テスト")
    
    header = ws.row_values(1)
    
    row_dict = {
        '日時': date.strftime("%Y/%m/%d"), '生徒名': name, 'テスト種別': test_type,
    }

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

#conference_report.py
def load_quiz_data_from_dedicated_sheet(student_name):
    """
    小テスト専用シートから特定の生徒のデータだけを読み込む
    """
    try:
        gc = get_gc_client()
        sh = gc.open_by_key(SPREADSHEET_ID)
        ws = sh.worksheet("小テスト記録")
        
        data = ws.get_all_records()
        df = pd.DataFrame(data)
        
        if df.empty:
            return pd.DataFrame()
            
        # その生徒のデータだけに絞り込む
        return df[df['名前'] == student_name]
    except Exception as e:
        return pd.DataFrame()

#multi_input.pyで使用
def _raw_get_all_teacher_names():
    """
    【裏方専用】Googleスプレッドシートから直接講師リストを取得する（生通信）
    ※この関数は外から直接呼ばない
    """
    gc = get_gc_client()
    sh = gc.open_by_key(SPREADSHEET_ID)
    sheet = sh.worksheet("講師マスタ")
    
    names = sheet.col_values(1)[1:] # 1行目の見出しを飛ばしてA列を取得
    names = sorted([name.strip() for name in names if name.strip()])
    
    return names

@st.cache_data(ttl=3600, show_spinner=False)
def get_all_teacher_names():
    """
    【全画面からの窓口】
    robust_api_call を使って安全に通信し、成功した結果だけをキャッシュする最強の盾！
    """
    from utils.api_guard import robust_api_call
    
    # 🌟 生通信関数を robust_api_call で守りながら実行（失敗した時の安全ネットは空のリスト []）
    lst = robust_api_call(_raw_get_all_teacher_names, fallback_value=[])
    
    # 🌟 リストの原本を保護するため、list() でコピーして返す（Mutation Error対策）
    return list(lst)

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
    """
    「授業ログ統合」シートから、特定の科目の「最新の引継ぎ事項」を抜き出す関数
    """
    try:
        df = get_all_logs() # 🌟 キャッシュされた統合データを爆速で読み込み！
        
        if df.empty or '名前' not in df.columns or '科目' not in df.columns or '次回への引継ぎ' not in df.columns:
            return "（シートの項目が正しく設定されていません）"
            
        # 名前と科目でフィルタリング（絞り込み）
        student_df = df[(df['名前'] == name) & (df['科目'] == subject)]
        
        if student_df.empty:
            return f"（{subject} の過去の記録は見つかりませんでした）"
            
        # 一番下の行（最新）を取得
        last_note = student_df['次回への引継ぎ'].iloc[-1]
        
        # 空欄やハイフン、NaN（無効な値）などをチェック
        if pd.notna(last_note) and str(last_note).strip() not in ["", "-", "nan"]:
            return str(last_note)
        else:
            return "（前回の引継ぎ事項は空欄でした）"
            
    except Exception as e:
        return f"（データ取得エラー: {e}）"

def get_last_homework_info(name, subject):
    """
    「授業ログ統合」シートから、前回の『次回の宿題テキスト』と『ページ数（範囲）』を探し出す関数
    """
    try:
        df = get_all_logs()
        if df.empty or '名前' not in df.columns or '科目' not in df.columns:
            return "なし", "-"
            
        if '次回の宿題テキスト' not in df.columns or '次回の宿題ページ数' not in df.columns:
            return "なし", "-"

        # 名前と科目でフィルタリング
        student_df = df[(df['名前'] == name) & (df['科目'] == subject)]
        
        if student_df.empty:
            return "なし", "-"
            
        text_name = student_df['次回の宿題テキスト'].iloc[-1]
        pages = student_df['次回の宿題ページ数'].iloc[-1]
        
        # NaN対策と文字化
        text_name_str = str(text_name).strip() if pd.notna(text_name) else ""
        pages_str = str(pages).strip() if pd.notna(pages) else ""

        final_text = text_name_str if text_name_str and text_name_str not in ["-", "nan"] else "なし"
        final_pages = pages_str if pages_str and pages_str != "nan" else "-"
        
        return final_text, final_pages
        
    except Exception as e:
        return "なし", "-"

def get_last_page_from_sheet(name, subject):
    """
    「授業ログ統合」シートから、特定の科目の前回の終了ページ（進捗）を探し出す関数
    """
    try:
        df = get_all_logs()
        if df.empty or '名前' not in df.columns or '科目' not in df.columns:
            return 0
            
        # 🌟 名前と科目でフィルタリング（絞り込み）
        student_df = df[(df['名前'] == name) & (df['科目'] == subject)]
        
        if student_df.empty:
            return 0
            
        # 統合シートの列名「終了ページ」または旧「ページ数」を探す
        col_name = '終了ページ' if '終了ページ' in df.columns else 'ページ数' if 'ページ数' in df.columns else None
        
        if not col_name:
            return 0
            
        last_page = student_df[col_name].iloc[-1]
        
        # 空っぽの場合は 0 を返す
        if pd.isna(last_page) or str(last_page).strip() in ["", "-", "nan"]:
            return 0
            
        try:
            # 昔のデータ（純粋な数字）なら、今まで通り整数にする
            return int(float(last_page))
        except ValueError:
            # 新しいデータ（「P.10〜20」など）や複数行の文字なら、そのまま文字として返す
            return str(last_page)
            
    except Exception as e:
        return 0

def save_self_study_record(date, name, start_time, end_time, break_time, actual_minutes, subject, content, points, grade_category="その他"):
    """自習の記録を全体シートと学年別シートの2箇所に同時保存する（APIエラー対策・複数校舎対応版）"""
    import time
    from utils.config import SELF_STUDY_SHEET_IDS
    import gspread # 🌟 書式設定で使うため
    
    max_retries = 3
    for attempt in range(max_retries):
        try:
            gc = get_gc_client()
            
            # 設定シートから現在の全校舎のプレフィックスと校舎名の対応を取得
            settings = load_system_settings()
            sys_branch = settings.get("メイン校舎名", "")
            
            branch_dict = {}
            if sys_branch:
                for b in sys_branch.split(', '):
                    if ':' in b:
                        b_name, pref = b.split(':')
                        branch_dict[pref.lower()] = b_name

            # 生徒マスタから名前を検索し、生徒ID（プレフィックス）を取得して校舎を特定
            student_master = get_student_master()
            student_row = student_master[student_master['生徒名'] == name]
            
            target_branch_name = "その他"
            if not student_row.empty:
                s_id = str(student_row['生徒ID'].values[0]).lower()
                for pref, b_name in branch_dict.items():
                    if s_id.startswith(pref):
                        target_branch_name = b_name
                        break
                        
            # 🌟 先生ご指定の順番（維持）
            # 💡 ここで str(date) として文字列で送るのではなく、
            #    純粋な日付文字列（例："2026/07/01"）としてそのままリストに入れます
            row_data = [
                str(date),         # 1列目: 日付
                name,              # 2列目: 名前
                subject,           # 3列目: 科目
                actual_minutes,    # 4列目: 実質勉強時間
                str(start_time),   # 5列目: 開始時間
                str(end_time),     # 6列目: 終了時間
                break_time,        # 7列目: 休憩
                content,           # 8列目: 内容
                points             # 9列目: ポイント
            ]
            
            # ==========================================
            # 🌟 共通処理：行を追加した直後にA列（日付）の書式を強制設定する関数
            # ==========================================
            def append_and_format_date(sheet, data):
                # 普通に行を追加する（USER_ENTEREDを使うとExcelのように賢く解釈してくれる）
                sheet.append_row(data, value_input_option="USER_ENTERED")
                
                # 追加された一番下の行のA列（日付セル）の書式を強制的に「日付(yyyy/mm/dd)」にする
                last_row = len(sheet.col_values(1))
                cell_range = f"A{last_row}"
                sheet.format(cell_range, {
                    "numberFormat": {
                        "type": "DATE",
                        "pattern": "yyyy/mm/dd"
                    }
                })

            # 1️⃣ 全体用のスプレッドシート（マスター）に保存
            sh_main = gc.open_by_key(SPREADSHEET_ID)
            worksheet_main = sh_main.worksheet("自習記録")
            append_and_format_date(worksheet_main, row_data)
            
            # 2️⃣ 学年・校舎別のスプレッドシートにも保存（該当する場合）
            target_sheet_id = SELF_STUDY_SHEET_IDS.get(target_branch_name, {}).get(grade_category)
            
            if target_sheet_id and not target_sheet_id.startswith("ここ"):
                sh_sub = gc.open_by_key(target_sheet_id)
                worksheet_sub = sh_sub.worksheet("自習記録")
                append_and_format_date(worksheet_sub, row_data)
                
            return True, "成功"
            
        except Exception as e:
            if attempt < max_retries - 1:
                time.sleep(2) # 失敗したら2秒待って再試行
                continue
            return False, str(e)

def add_new_textbook(new_name):
    import streamlit as st
    gc = get_gc_client()
    try:
        sh = gc.open_by_key(SPREADSHEET_ID)
        worksheet = sh.worksheet("テキスト情報一覧")
        
        # 🌟 5列構成（テキスト, 章, 単元名, 開始ページ, 終了ページ）に合わせて追加
        worksheet.append_row([new_name, "-", "-", "-", "-"])
        
        return True
    except Exception as e:
        st.error(f"🚨 新規テキストの裏側でエラー発生: {e}")
        return False

@st.cache_data(ttl=3600, show_spinner=False)
def get_textbook_master():
    """テキストと章、および単元名を取得する"""
    try:
        gc = get_gc_client()
        sh = gc.open_by_key(SPREADSHEET_ID)
        worksheet = sh.worksheet("テキスト情報一覧") 
        
        # 🌟 ゼロ落ち（01 が 1 になるバグ）を防ぐため numericise_ignore を追加
        records = worksheet.get_all_records(numericise_ignore=["all"])
        
        master_dict = {}
        for row in records:
            text_name = str(row.get("テキスト", "")).strip()
            chap = str(row.get("章", "")).strip()
            # 🌟 新しく追加した「単元名」列（または章名）を読み取る
            chap_name = str(row.get("単元名", row.get("章名", ""))).strip()
            
            if text_name and chap:
                if text_name not in master_dict:
                    # リストではなく、章番号をキーにした辞書にする
                    master_dict[text_name] = {}
                master_dict[text_name][chap] = chap_name
                
        return master_dict
        
    except Exception as e:
        import pandas as pd
        print(f"マスタ取得の裏側でエラー発生: {e}")
        return {}

def update_student_homework_rate(student_name, *args):
    """
    統合ログから今月の宿題・小テストデータを集計し、
    生徒マスターの「宿題履行率」と「やる気ランク」を自動更新する関数
    """
    from utils.calc_logic import calculate_quiz_points, calculate_motivation_rank
    import datetime
    import pandas as pd
    
    # 🌟 1. 統合シートから全授業ログを一括取得（キャッシュ経由で爆速）
    df_all = get_all_logs()
    if df_all.empty or "APIエラー発生" in df_all.columns: 
        return
        
    name_col = '名前' if '名前' in df_all.columns else '生徒名'
    df_student = df_all[df_all[name_col] == student_name].copy()
    
    if df_student.empty:
        return

    # 🌟 2. 「今月」のデータに絞り込み
    df_student['日時'] = pd.to_datetime(df_student['日時'], format='mixed', errors='coerce')
    today = datetime.date.today()
    df_this_month = df_student[
        (df_student['日時'].dt.month == today.month) & 
        (df_student['日時'].dt.year == today.year)
    ]

    if df_this_month.empty:
        return

    # 🌟 3. 今月の「宿題ページ数」の合計を出す
    total_assigned = 0
    total_completed = 0

    # 列名の揺れ吸収（統合シートの設定に合わせる）
    assigned_col = '出した宿題P' if '出した宿題P' in df_this_month.columns else '指示ページ数'
    completed_col = 'やった宿題P' if 'やった宿題P' in df_this_month.columns else '実施ページ数'

    if assigned_col in df_this_month.columns and completed_col in df_this_month.columns:
        total_assigned = pd.to_numeric(df_this_month[assigned_col], errors='coerce').fillna(0).sum()
        total_completed = pd.to_numeric(df_this_month[completed_col], errors='coerce').fillna(0).sum()

    # 宿題履行率の計算
    if total_assigned > 0:
        hw_rate = min(100.0, (total_completed / total_assigned) * 100)
    else:
        hw_rate = 0.0
    hw_rate = round(hw_rate, 1)

    # 🌟 4. 今月の小テストのポイントを計算（小テスト統合シートから取得！）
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
            
    # 🌟 5. 新しいやる気ランクを算出
    new_motivation = calculate_motivation_rank(hw_rate, total_points, 0)
    
    # 🌟 6. 生徒マスター（設定_生徒情報）を直接更新する裏方処理へ渡す
    _update_student_master_row(student_name, hw_rate, new_motivation)

def _update_student_master_row(student_name, hw_rate, motivation_rank):
    """設定_生徒情報シートの該当生徒の行だけをピンポイントで更新する裏方関数"""
    gc = get_gc_client()
    try:
        sh = gc.open_by_key(SPREADSHEET_ID)
        ws = sh.worksheet("設定_生徒情報")
        all_data = ws.get_all_values()
        
        if len(all_data) <= 1: return
        header = all_data[0]
        
        try:
            name_idx = header.index("生徒名")
            hw_idx = header.index("宿題履行率")
            mot_idx = header.index("やる気ランク")
        except ValueError:
            return # 列が見つからない場合は処理しない
        
        # 生徒を探して該当するマスだけを直接上書き
        for i in range(1, len(all_data)):
            if all_data[i][name_idx] == student_name:
                ws.update_cell(i + 1, hw_idx + 1, f"{hw_rate}%")
                ws.update_cell(i + 1, mot_idx + 1, motivation_rank)
                # キャッシュもクリアして次の画面表示を最新に保つ
                if hasattr(get_student_master, "clear"):
                    get_student_master.clear()
                break
    except Exception as e:
        print(f"生徒マスター更新エラー: {e}")

@st.cache_data(ttl=3600, show_spinner=False)
def get_type_advice_dict():
    """
    「設定_生徒タイプ」シートから、タイプ名とアドバイス内容を取得する
    """
    try:
        gc = get_gc_client()
        sh = gc.open_by_key(SPREADSHEET_ID)
        worksheet = sh.worksheet("設定_生徒タイプ")
        
        all_records = worksheet.get_all_values()
        advice_dict = {}
        
        # 1行目（ヘッダー）を飛ばして取得
        for row in all_records[1:]:
            if len(row) >= 2:
                type_name = row[0].strip()
                advice = row[1].strip()
                if type_name and advice:
                    advice_dict[type_name] = advice
                    
        return advice_dict
    except Exception as e:
        print(f"生徒タイプ設定の読み込みエラー: {e}")
        # 万が一シートがない時のための安全装置（デフォルト値）
        return {
            "充実": "【充実タイプ】成長を実感できる小さなステップを提示し、達成感を味わわせましょう。",
            "訓練": "【訓練タイプ】日々のルーチンや計画ができているかをチェックし、継続を褒めましょう。",
            "実用": "【実用タイプ】この単元が将来どう役立つか、試験でどう活きるか目的を伝えましょう。",
            "関係": "【関係タイプ】まずは感情に寄り添い、安心感と信頼関係を築く声かけをしましょう。",
            "自尊": "【自尊タイプ】本人の工夫や個性を尊重し、できるだけ本人に考えさせて認めましょう。",
            "報酬": "【報酬タイプ】頑張ったことに対して、明確なご褒美（ポイントや称賛）を与えましょう。"
        }

def save_draft_to_sheet(username, draft_data):
    """【下書き機能】データを暗号化してスプレッドシートに保存する"""
    try:
        import gspread
        gc = get_gc_client()
        sh = gc.open_by_key(SPREADSHEET_ID)
        ws = sh.worksheet("下書き保存")
        
        # 🌟 日付データなどを安全に保存するため、データを丸ごと文字列（base64）に変換する魔法
        b64_data = base64.b64encode(pickle.dumps(draft_data)).decode('utf-8')
        now_str = datetime.now().strftime("%Y/%m/%d %H:%M:%S")
        
        all_records = ws.get_all_values()
        target_row = -1
        
        # すでにこのユーザーの保存データがあるか探す
        for i, row in enumerate(all_records):
            if len(row) > 0 and row[0] == username:
                target_row = i + 1
                break
                
        if target_row != -1:
            # 上書き保存
            ws.update(range_name=f"A{target_row}:C{target_row}", values=[[username, b64_data, now_str]])
        else:
            # 新規保存
            ws.append_row([username, b64_data, now_str])
        return True, now_str
    except Exception as e:
        print(f"下書き保存エラー: {e}")
        return False, None

def load_draft_from_sheet(username):
    """【下書き機能】スプレッドシートからデータを取得し、復元する"""
    try:
        import gspread
        gc = get_gc_client()
        sh = gc.open_by_key(SPREADSHEET_ID)
        ws = sh.worksheet("下書き保存")
        
        all_records = ws.get_all_values()
        for row in all_records:
            if len(row) >= 3 and row[0] == username:
                b64_data = row[1]
                timestamp = row[2]
                if b64_data:
                    # 文字列を元のデータ（辞書）に戻す魔法
                    draft_data = pickle.loads(base64.b64decode(b64_data))
                    return draft_data, timestamp
        return None, None
    except Exception as e:
        print(f"下書き読み込みエラー: {e}")
        return None, None

def delete_draft_from_sheet(username):
    """【下書き機能】保存データを空にする"""
    try:
        import gspread
        gc = get_gc_client()
        sh = gc.open_by_key(SPREADSHEET_ID)
        ws = sh.worksheet("下書き保存")
        
        all_records = ws.get_all_values()
        for i, row in enumerate(all_records):
            if len(row) > 0 and row[0] == username:
                # データを消去（行を消すとズレるので、B・C列だけ空にする）
                ws.update(range_name=f"B{i+1}:C{i+1}", values=[["", ""]])
                return True
        return True
    except Exception as e:
        print(f"下書き削除エラー: {e}")
        return False

#edit_input.py
def update_lesson_record_in_sheet(date_str, student_name, class_slot, new_data):
    """
    【修正用】指定された「日付・生徒名・授業コマ」に一致する行を探し出し、新しいデータで上書きする関数
    """
    import gspread
    gc = get_gc_client()
    try:
        sh = gc.open_by_key(SPREADSHEET_ID)
        ws = sh.worksheet("授業ログ統合") 
        
        all_values = ws.get_all_values()
        if not all_values:
            return False
            
        header = all_values[0]

        target_row_idx = -1
        # 一致する行を検索
        for i, row in enumerate(all_values):
            if i == 0: continue
            row_dict = dict(zip(header, row))
            
            # 日付、生徒名、コマが完全一致する行を探す
            if str(row_dict.get('日時', '')).startswith(date_str) and row_dict.get('名前') == student_name and row_dict.get('授業コマ') == class_slot:
                target_row_idx = i + 1 # gspreadは1始まりのため
                existing_row = row
                break

        if target_row_idx == -1:
            return False # 見つからなかった

        # 新しいデータで既存の行を書き換え
        for col_name, new_val in new_data.items():
            if col_name in header:
                col_idx = header.index(col_name)
                existing_row[col_idx] = str(new_val)

        # A列から最後の列まで、その1行だけをガバッと上書き！
        range_label = f"A{target_row_idx}:{gspread.utils.rowcol_to_a1(target_row_idx, len(header))}"
        ws.update(range_name=range_label, values=[existing_row])
        return True
        
    except Exception as e:
        print(f"修正上書き中にエラー発生: {e}")
        return False

def update_quiz_record_in_sheet(date_str, student_name, quiz_name, old_unit, new_unit, new_score):
    """
    【修正用】指定された「日付・生徒名・テスト名・元の単元」に一致する小テストを探し出し、上書きする関数
    """
    gc = get_gc_client()
    try:
        sh = gc.open_by_key(SPREADSHEET_ID)
        ws = sh.worksheet("小テスト記録") 
        
        all_values = ws.get_all_values()
        if not all_values: return False
        
        header = all_values[0]
        target_row_idx = -1
        
        for i, row in enumerate(all_values):
            if i == 0: continue
            row_dict = dict(zip(header, row))
            
            if str(row_dict.get('日時', '')).startswith(date_str) and \
               row_dict.get('名前') == student_name and \
               row_dict.get('テキスト') == quiz_name and \
               str(row_dict.get('単元', '')) == str(old_unit):
                
                target_row_idx = i + 1 
                existing_row = row
                break
        
        if target_row_idx == -1: return False # 見つからなかった
        
        # 新しい単元と点数で上書き
        if '単元' in header:
            existing_row[header.index('単元')] = str(new_unit)
        if '点数' in header:
            existing_row[header.index('点数')] = str(new_score)
            
        range_label = f"A{target_row_idx}:{gspread.utils.rowcol_to_a1(target_row_idx, len(header))}"
        ws.update(range_name=range_label, values=[existing_row])
        return True
        
    except Exception as e:
        print(f"小テスト修正上書き中にエラー発生: {e}")
        return False

#trial_input
def save_trial_lesson_to_spreadsheet(date, student_name, subject, text_name, advanced_p, quiz_records, teacher_name, class_type, attendance, class_slot, advice, parent_msg, next_handover, late_time, concentration, reaction):
    """
    体験授業の記録を「体験授業ログ」シートに保存する
    """
    import gspread
    gc = get_gc_client()
    try:
        sh = gc.open_by_key(SPREADSHEET_ID)
        ws = sh.worksheet("体験授業ログ")
        
        # 小テストの記録を1つの文字列にまとめる（例: "英単語(1回): 90点、漢字(2回): 100点"）
        quiz_str = ""
        if quiz_records:
            quiz_str = "、".join([f"{q['quiz_name']}({q['unit']}回): {q['score']}点" for q in quiz_records])
            
        new_row = [
            date.strftime("%Y/%m/%d"), # A: 日時
            teacher_name,             # B: 担当講師
            class_type,               # C: 授業形態
            class_slot,               # D: 授業コマ
            student_name,             # E: 名前
            attendance,               # F: 出欠
            f"{late_time}分",         # G: 遅刻時間
            subject,                  # H: 科目
            text_name,                # I: テキスト
            advanced_p,               # J: 終了ページ
            quiz_str,                 # K: 小テスト記録
            "",                       # L: やる気ランク (後で計算して入れたい場合はロジックを追加)
            concentration,            # M: 集中力
            reaction,                 # N: ミスへの反応
            advice,                   # O: 授業アドバイス
            parent_msg,               # P: 保護者への連絡
            next_handover             # Q: 次回への引継ぎ
        ]
        ws.append_row(new_row)
        return True
    except Exception as e:
        print(f"体験授業記録の保存エラー: {e}")
        return False

#dashboard.py
@st.cache_data(ttl=60, show_spinner=False)
def load_quiz_records():
    """
    全員共通の「小テスト記録」シートから全データを読み込む
    """
    gc = get_gc_client()
    try:
        sh = gc.open_by_key(SPREADSHEET_ID)
        # 固定で「小テスト記録」という名前のシートを開く
        return pd.DataFrame(sh.worksheet("小テスト記録").get_all_records())
    except Exception as e:
        print(f"Error loading quiz records: {e}")
        return pd.DataFrame()

@st.cache_data(ttl=3600)
def get_quiz_maker_sheets():
    gc = get_gc_client()
    sh = gc.open_by_key(SPREADSHEET_ID)
    ws = sh.worksheet("設定_小テスト一覧")
    
    # get_all_records() は1行目を見出し(キー)として取得してくれます
    records = ws.get_all_records()

    quiz_data = {}
    for row in records:
        name = str(row.get('テスト名', ''))
        if name:
            # 💡 空文字や文字列対策：確実に「数値」に変換する！
            raw_marks = row.get('満点', 100)
            try:
                # 文字列の "20" などもここで数値(float)になる
                full_marks = float(raw_marks)
            except ValueError:
                # 空文字 "" などで変換に失敗した場合は100点とする
                full_marks = 100.0 
                
            # 🌟 【ここを追加！】スプレッドシートから「用紙サイズ」を取得する
            # ※「用紙サイズ」という列がない、または空欄の場合は "A4" にします
            raw_size = str(row.get('用紙サイズ', 'A4')).strip()
            paper_size = raw_size if raw_size else "A4"
                
            quiz_data[name] = {
                "id": str(row.get('スプレッドシートID', '')),
                "full_marks": full_marks, # 数値化したものをセット
                "サイズ": paper_size      # 🌟 ここで取得したサイズも一緒に保存！
            }
    return quiz_data

def get_student_self_study_points(student_name):
    """「自習記録」シートから、指定した生徒の累計獲得ポイントを取得する"""
    try:
        gc = get_gc_client() 
        sh = gc.open_by_key(SPREADSHEET_ID)
        worksheet = sh.worksheet("自習記録")
        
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
    gc = get_gc_client()
    sh = gc.open_by_key(SPREADSHEET_ID)
    ws = sh.worksheet("成績_定期テスト")
    return pd.DataFrame(ws.get_all_records())

def update_quiz_master_defaults(selected_quiz_names):
    """
    「設定_小テスト一覧」シートのE列（デフォルト表示フラグ）を
    選択されたテスト名に合わせて一括更新する
    """
    try:
        gc = get_gc_client()
        sh = gc.open_by_key(SPREADSHEET_ID)
        ws = sh.worksheet("設定_小テスト一覧")
        
        all_values = ws.get_all_values()
        if not all_values:
            return False
            
        # 1行目はヘッダー
        new_e_col = [["デフォルト"]]
        
        # 2行目以降の各テスト名を見て、選択されているものは「ON」、それ以外は空欄にする
        for row in all_values[1:]:
            t_name = str(row[0]).strip() if len(row) > 0 else ""
            if t_name in selected_quiz_names:
                new_e_col.append(["ON"])
            else:
                new_e_col.append([""])
                
        # E1からE列の末尾までを一瞬で一括更新（API消費も1回で爆速）
        end_row = len(all_values)
        ws.update(f"E1:E{end_row}", new_e_col)
        
        st.cache_data.clear()
        return True
    except Exception as e:
        print(f"デフォルト設定の更新エラー: {e}")
        return False

#self_study_edit.py
def update_self_study_record(target_data, new_data):
    """
    過去の自習記録を修正・上書き保存する関数（全体シートと学年別シートの2箇所同時対応）
    """
    import gspread
    from utils.config import SELF_STUDY_SHEET_IDS
    
    try:
        gc = get_gc_client()
        
        # 🌟 設定シートから現在の全校舎のプレフィックスと校舎名の対応を取得
        settings = load_system_settings()
        sys_branch = settings.get("メイン校舎名", "")
        
        branch_dict = {}
        if sys_branch:
            for b in sys_branch.split(', '):
                if ':' in b:
                    b_name, pref = b.split(':')
                    branch_dict[pref.lower()] = b_name

        # 🌟 生徒マスタから名前を検索し、生徒IDを取得して校舎と学年を特定
        student_master = get_student_master()
        target_name = target_data.get("名前")
        student_row = student_master[student_master['生徒名'] == target_name]
        
        target_branch_name = "その他"
        grade_category = "その他"
        
        if not student_row.empty:
            s_id = str(student_row['生徒ID'].values[0]).lower()
            grade_raw = str(student_row['学年'].values[0])
            
            for pref, b_name in branch_dict.items():
                if s_id.startswith(pref):
                    target_branch_name = b_name
                    break
                    
            if "小" in grade_raw: grade_category = "小学生"
            elif "中" in grade_raw: grade_category = "中学生"
            elif "高" in grade_raw: grade_category = "高校生"
            
        # 🌟 更新対象のシートIDリスト（1.全体用マスタ ＋ 2.学年・校舎別用）
        target_sheets = [SPREADSHEET_ID]
        sub_sheet_id = SELF_STUDY_SHEET_IDS.get(target_branch_name, {}).get(grade_category)
        
        if sub_sheet_id and not sub_sheet_id.startswith("ここ"):
            target_sheets.append(sub_sheet_id)

        success_flag = False

        # 🌟 2つのシート両方に対して更新処理を実行するループ
        for sheet_id in target_sheets:
            try:
                sh = gc.open_by_key(sheet_id)
                ws = sh.worksheet("自習記録")
                records = ws.get_all_values()
                if not records: continue
                
                header = records[0]
                # ヘッダー列名の揺れを吸収するマッピング（保存先シートによって列名が少し違っても対応可能）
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
                for i, row in enumerate(records[1:], start=2): # 1行目はヘッダーなので2行目から
                    if len(row) > max(col_idx.values(), default=0):
                        r_name = row[col_idx.get("名前", -1)]
                        r_date = row[col_idx.get("日付", -1)]
                        r_start = row[col_idx.get("開始", -1)]
                        
                        # 検索条件：名前、日付、開始時間(hh:mm) が一致する行を探す
                        if str(r_name).strip() == str(target_name).strip() and \
                           str(r_date).strip() == str(target_data.get("日付")).strip() and \
                           str(r_start).strip()[:5] == str(target_data.get("開始")).strip()[:5]:
                            target_row_idx = i
                            break
                            
                # 見つかった場合はその行の特定のセルだけを更新する
                if target_row_idx != -1:
                    update_cells = []
                    for new_key, val in new_data.items():
                        if new_key in col_idx:
                            c_idx = col_idx[new_key] + 1 # gspreadは1-indexed
                            update_cells.append(gspread.Cell(target_row_idx, c_idx, val))
                            
                    if update_cells:
                        ws.update_cells(update_cells, value_input_option='USER_ENTERED')
                        success_flag = True
                        
            except Exception as e:
                print(f"シート({sheet_id})の更新スキップ: {e}")
                continue # 片方のシートがなくても、もう片方は更新を続ける

        if success_flag:
            return True, "成功"
        else:
            return False, "修正対象の記録が見つかりませんでした。"
            
    except Exception as e:
        return False, str(e)

def delete_self_study_record(target_data):
    """
    過去の自習記録を削除する関数（全体シートと学年別シートの2箇所同時対応）
    """
    from utils.config import SELF_STUDY_SHEET_IDS
    
    try:
        gc = get_gc_client()
        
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
        student_row = student_master[student_master['生徒名'] == target_name]
        
        target_branch_name = "その他"
        grade_category = "その他"
        
        if not student_row.empty:
            s_id = str(student_row['生徒ID'].values[0]).lower()
            grade_raw = str(student_row['学年'].values[0])
            
            for pref, b_name in branch_dict.items():
                if s_id.startswith(pref):
                    target_branch_name = b_name
                    break
                    
            if "小" in grade_raw: grade_category = "小学生"
            elif "中" in grade_raw: grade_category = "中学生"
            elif "高" in grade_raw: grade_category = "高校生"
            
        target_sheets = [SPREADSHEET_ID]
        sub_sheet_id = SELF_STUDY_SHEET_IDS.get(target_branch_name, {}).get(grade_category)
        
        if sub_sheet_id and not sub_sheet_id.startswith("ここ"):
            target_sheets.append(sub_sheet_id)

        success_flag = False

        for sheet_id in target_sheets:
            try:
                sh = gc.open_by_key(sheet_id)
                ws = sh.worksheet("自習記録")
                records = ws.get_all_values()
                if not records: continue
                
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
                    # 🌟 見つかった行を丸ごと削除する
                    ws.delete_rows(target_row_idx)
                    success_flag = True
                        
            except Exception as e:
                print(f"シート({sheet_id})の削除スキップ: {e}")
                continue 

        if success_flag:
            return True, "成功"
        else:
            return False, "削除対象の記録が見つかりませんでした。"
            
    except Exception as e:
        return False, str(e)

#self_study_dashboard.py
def load_self_study_data():
    """自習記録シートから全データを取得してシステム用の表（データフレーム）にして返す"""
    try:
        # 👇👇 🚨 ここにも鍵を取り付けました！！ 🚨 👇👇
        gc = get_gc_client()
        sh = gc.open_by_key(SPREADSHEET_ID)
        
        worksheet = sh.worksheet("自習記録")
        # 1行目が見出し（日付、生徒名…）になっている前提で全データを取得
        data = worksheet.get_all_records()
        import pandas as pd
        df = pd.DataFrame(data)
        return df
    except Exception as e:
        print(f"自習記録の読み込みエラー: {e}")
        import pandas as pd
        return pd.DataFrame()

def sync_self_study_settings_add(student_id, name, grade_raw):
    """新入生を自習管理スプレッドシートの「設定」シートに自動追加する（複数校舎対応）"""
    import time
    from utils.config import SELF_STUDY_SHEET_IDS
    
    # 🌟 設定シートから現在の全校舎のプレフィックスと校舎名の対応を取得
    settings = load_system_settings()
    sys_branch = settings.get("メイン校舎名", "")
    
    branch_dict = {}
    if sys_branch:
        for b in sys_branch.split(', '):
            if ':' in b:
                b_name, pref = b.split(':')
                branch_dict[pref.lower()] = b_name

    # 生徒IDの1文字目を取得して小文字に変換
    prefix = str(student_id)[0].lower()
    
    # 🌟 プレフィックスから校舎名を特定
    target_branch_name = branch_dict.get(prefix)
    
    if not target_branch_name:
        return False, f"ID頭文字 '{prefix}' に対応する校舎が見つかりません"

    grade_category = "その他"
    if "小" in grade_raw: grade_category = "小学生"
    elif "中" in grade_raw: grade_category = "中学生"
    elif "高" in grade_raw: grade_category = "高校生"
    
    # config.pyから対象のシートIDを取得
    target_sheet_id = SELF_STUDY_SHEET_IDS.get(target_branch_name, {}).get(grade_category)
    
    # IDがまだ設定されていない場合はスキップする安全設計
    if not target_sheet_id or target_sheet_id.startswith("ここ"): return True, "対象外"

    try:
        gc = get_gc_client()
        sh = gc.open_by_key(target_sheet_id)
        worksheet = sh.worksheet("設定")
        
        records_a_col = worksheet.col_values(1)
        next_row = len(records_a_col) + 1
        worksheet.update_cell(next_row, 1, name)
        
        try:
            sh.worksheet(name) # すでにシートが存在するかチェック
        except:
            # シートが存在しない場合のみ作成処理を行う
            template_ws = sh.worksheet("テンプレート")
            new_ws = sh.duplicate_sheet(template_ws.id, new_sheet_name=name)
            
            # B8〜B12の数式を取得
            formulas = template_ws.get("B8:B12", value_render_option="FORMULA")
            new_formulas = []
            
            for row in formulas:
                if row and len(row) > 0:
                    # "'設定'!A1" を "生徒名" に置換（先生のマクロと同じ処理）
                    f_str = str(row[0]).replace("'設定'!A1", f'"{name}"')
                    new_formulas.append([f_str])
                else:
                    new_formulas.append([""])
                    
            try:
                new_ws.update(values=new_formulas, range_name="B8:B12", value_input_option="USER_ENTERED")
            except TypeError:
                new_ws.update("B8:B12", new_formulas, value_input_option="USER_ENTERED")
        return True, "成功"
    except Exception as e:
        return False, str(e)

def sync_self_study_settings_remove(student_id, name):
    """退塾生を自習管理スプレッドシートの「設定」シートから自動削除する（複数校舎対応）"""
    import time
    from utils.config import SELF_STUDY_SHEET_IDS
    
    # 🌟 設定シートから現在の全校舎のプレフィックスと校舎名の対応を取得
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
        
    # config.pyから対象の校舎のシートID一覧（小中高すべて）を取得
    target_grade_sheets = SELF_STUDY_SHEET_IDS.get(target_branch_name, {})
    
    try:
        gc = get_gc_client()
        for sheet_id in target_grade_sheets.values():
            if not sheet_id or sheet_id.startswith("ここ"): continue
            try:
                sh = gc.open_by_key(sheet_id)
                worksheet = sh.worksheet("設定")
                
                records = worksheet.col_values(1)
                if name in records:
                    row_idx = records.index(name) + 1 
                    worksheet.delete_rows(row_idx)
                    
                    protected_sheets = ['設定', 'テンプレート', '自習記録', '棒グラフ']
                    if name not in protected_sheets:
                        try:
                            target_ws = sh.worksheet(name)
                            sh.del_worksheet(target_ws)
                        except:
                            pass
            except:
                continue 
        return True, "成功"
    except Exception as e:
        return False, str(e)

def update_self_study_dashboard_date(sheet_id, year, month):
    """自習ダッシュボードの年月（設定シートのC1, D1）を更新する"""
    try:
        gc = get_gc_client()
        sh = gc.open_by_key(sheet_id)
        worksheet = sh.worksheet("設定")
        
        # C1セルに「年」、D1セルに「月」を書き込む
        worksheet.update_acell('C1', year)
        worksheet.update_acell('D1', month)
        
        return True, "成功"
    except Exception as e:
        return False, str(e)

#quiz_dashboard.py
@st.cache_data(ttl=600, show_spinner=False)
def get_quiz_master_dict():
    """
    「設定_小テスト一覧」シートから、テスト名と満点・用紙サイズ、
    および「ダッシュボードのデフォルト表示フラグ」の対応表を取得する
    """
    try:
        gc = get_gc_client()
        sh = gc.open_by_key(SPREADSHEET_ID)
        worksheet = sh.worksheet("設定_小テスト一覧")
        
        all_records = worksheet.get_all_values()
        master_dict = {}
        
        for row in all_records[1:]:
            if len(row) >= 3:
                quiz_key = f"{row[0]}_{row[1]}"
                
                try:
                    full_marks = float(row[2])
                except ValueError:
                    full_marks = 100 
                    
                if len(row) >= 4 and row[3].strip() != "":
                    paper_size = row[3].strip()
                else:
                    paper_size = "A4"

                # 🌟 NEW: E列（5列目）をチェックして、デフォルト表示するか判定する
                # 「ON」「★」「表示」など、何かしら文字が入っていれば True とする
                is_default = False
                if len(row) >= 5 and str(row[4]).strip() != "":
                    is_default = True
                
                master_dict[quiz_key] = {
                    "full_marks": full_marks,
                    "サイズ": paper_size,
                    "is_default": is_default # 🌟 辞書にフラグを追加！
                }
                
        return master_dict
    except Exception as e:
        print(f"小テスト設定の読み込みエラー: {e}")
        return {}

def save_quizzes_to_dedicated_sheet(rows):
    """
    【バルク対応】小テスト専用シートに複数の記録をまとめて一括保存する関数
    rows: [ [日時, 名前, テキスト, 単元, 点数, ミス番号, 実施形態], [...] ] の二次元リスト
    """
    if not rows:
        return True
        
    gc = get_gc_client()
    sh = gc.open_by_key(SPREADSHEET_ID)
    ws = sh.worksheet("小テスト記録")
    
    # 🌟 gspreadの append_rows を使うことで、二次元配列を一撃で追加！通信は1回のみ！
    # value_input_option="RAW" を添えて、Googleの勝手な型変換によるバグを防御します
    ws.append_rows(rows, value_input_option="RAW")
    return True

def update_quiz_record(target_data, new_data):
    """
    小テストの特定の記録を探して書き換える（更新）
    target_data: 変更前のデータ（検索用キー） {'名前': '...', '日時': '...', 'テキスト': '...', '単元': '...'}
    new_data: 変更後のデータ {'日時': '...', '単元': '...', '点数': '...'}
    """
    try:
        gc = get_gc_client()
        sh = gc.open_by_key(SPREADSHEET_ID)
        ws = sh.worksheet("小テスト記録")
        
        # 全データを取得して、該当する行を探す
        all_records = ws.get_all_values()
        if not all_records:
            return False
            
        header = all_records[0]
        # 列のインデックスを特定
        idx_date = header.index("日時")
        idx_name = header.index("名前")
        idx_quiz = header.index("テキスト")
        idx_unit = header.index("単元")
        idx_score = header.index("点数")
        
        target_row_number = None
        
        # 下（新しいデータ）から探す方が早い可能性が高いため逆順ループ
        for i in range(len(all_records) - 1, 0, -1):
            row = all_records[i]
            if len(row) > idx_score:
                if (str(row[idx_name]) == str(target_data["名前"]) and
                    str(row[idx_date]) == str(target_data["日時"]) and
                    str(row[idx_quiz]) == str(target_data["テキスト"]) and
                    str(row[idx_unit]) == str(target_data["単元"])):
                    
                    target_row_number = i + 1  # スプレッドシートの行番号は1始まり
                    break
        
        if target_row_number:
            # 該当行が見つかったら、必要なセルだけをピンポイントで更新（1回の通信で済ませる）
            cells_to_update = [
                gspread.Cell(row=target_row_number, col=idx_date + 1, value=new_data["日時"]),
                gspread.Cell(row=target_row_number, col=idx_unit + 1, value=new_data["単元"]),
                gspread.Cell(row=target_row_number, col=idx_score + 1, value=new_data["点数"])
            ]
            ws.update_cells(cells_to_update, value_input_option='RAW')
            return True
        else:
            print("更新対象の行が見つかりませんでした")
            return False
            
    except Exception as e:
        print(f"小テスト更新エラー: {e}")
        return False

def delete_quiz_record(target_data):
    """
    小テストの特定の記録を探して行ごと削除する
    target_data: 削除対象のデータ（検索用キー） {'名前': '...', '日時': '...', 'テキスト': '...', '単元': '...'}
    """
    try:
        gc = get_gc_client()
        sh = gc.open_by_key(SPREADSHEET_ID)
        ws = sh.worksheet("小テスト記録")
        
        all_records = ws.get_all_values()
        if not all_records:
            return False
            
        header = all_records[0]
        idx_date = header.index("日時")
        idx_name = header.index("名前")
        idx_quiz = header.index("テキスト")
        idx_unit = header.index("単元")
        
        target_row_number = None
        
        # 逆順で探す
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
            # 行を丸ごと削除する
            ws.delete_rows(target_row_number)
            return True
        else:
            print("削除対象の行が見つかりませんでした")
            return False
            
    except Exception as e:
        print(f"小テスト削除エラー: {e}")
        return False

#quiz_maker.py
def add_quiz_maker_sheet(test_name, sheet_id, full_marks, paper_size="A4"): # 🌟 ここに full_marks を追加！
    gc = get_gc_client()
    sh = gc.open_by_key(SPREADSHEET_ID)
    ws = sh.worksheet("設定_小テスト一覧")
    ws.append_row([test_name, sheet_id, full_marks, paper_size])
    st.cache_data.clear()

def delete_quiz_maker_sheet(test_name):
    gc = get_gc_client()
    sh = gc.open_by_key(SPREADSHEET_ID)
    ws = sh.worksheet("設定_小テスト一覧")
    cell = ws.find(test_name, in_column=1)
    if cell: ws.delete_rows(cell.row)
    st.cache_data.clear()

#student_portal.py
def move_student_to_inactive_sheet(student_id):
    """現役の生徒情報を退塾生用シートに移動し、現役名簿から削除する"""
    try:
        gc = get_gc_client()
        sh = gc.open_by_key(SPREADSHEET_ID)
        
        # 1. 現役生シートから該当生徒のデータを取得
        ws_active = sh.worksheet("設定_生徒情報")
        records = ws_active.get_all_records()
        
        row_idx = None
        student_data = None
        for i, row in enumerate(records):
            if str(row.get("生徒ID")).strip() == str(student_id).strip():
                row_idx = i + 2 # ヘッダー分+1、インデックス0始まり分+1
                student_data = list(row.values())
                break
                
        if not row_idx or not student_data:
            return False, "対象の生徒データが見つかりませんでした。"
            
        # 2. 退塾生用シート（なければ自動作成）にデータを追加
        try:
            ws_inactive = sh.worksheet("退塾生情報")
        except gspread.exceptions.WorksheetNotFound:
            # 既存の列構成と同じ幅で作成
            headers = ws_active.row_values(1)
            ws_inactive = sh.add_worksheet(title="退塾生情報", rows="500", cols=str(len(headers)))
            ws_inactive.append_row(headers)
            
        ws_inactive.append_row(student_data)
        
        # 3. 現役生シートから行を完全に削除
        ws_active.delete_rows(row_idx)
        return True, "成功"
    except Exception as e:
        return False, str(e)

#school_homework.py
@st.cache_data(ttl=600) # 短めのキャッシュでリアルタイム性を確保
def load_school_homework_data():
    """学校の課題データを全件取得（APIエラー対策版）"""

    gc = get_gc_client()
    max_retries = 5
    for attempt in range(max_retries):
        try:
            sh = gc.open_by_key(SPREADSHEET_ID)
            ws = sh.worksheet("学校課題管理")
            data = ws.get_all_records()
            return pd.DataFrame(data)
        except Exception as e:
            if attempt < max_retries - 1:
                time.sleep(2 ** attempt)
            else:
                st.error(f"データ取得に失敗しました: {e}")
                return pd.DataFrame()

def update_homework_status(row_index, new_status):
    """課題のステータスを更新（row_indexはDataFrameのインデックス+2）"""

    gc = get_gc_client()
    for attempt in range(3):
        try:
            sh = gc.open_by_key(SPREADSHEET_ID)
            ws = sh.worksheet("学校課題管理")
            # ステータス列（I列 = 9番目）を更新
            ws.update_cell(row_index, 9, new_status)
            return True
        except Exception:
            time.sleep(2)
    return False

def add_school_homework_multi(nendo, gakki, test_type, student_list, subject, task_list, deadline, memo):
    """
    複数人の生徒に対し、複数の課題を一括で登録する
    task_list: ['課題1', '課題2', ...] というリスト形式
    """
    if not student_list or not task_list:
        return False, "生徒または課題が空です。"

    gc = get_gc_client()
    max_retries = 3
    
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    deadline_str = deadline.strftime("%Y-%m-%d") if hasattr(deadline, 'strftime') else str(deadline)
    
    # 全生徒 × 全課題 の行データを作成
    rows_to_add = []
    for task in task_list:
        for student in student_list:
            rows_to_add.append([
                now_str,
                nendo,
                gakki,
                test_type,
                student,
                subject,
                task,
                deadline_str,
                "未着手",
                memo
            ])

    last_error = ""
    for attempt in range(max_retries):
        try:
            sh = gc.open_by_key(SPREADSHEET_ID)
            ws = sh.worksheet("学校課題管理")
            ws.append_rows(rows_to_add, value_input_option="USER_ENTERED")
            return True, "成功"
        except Exception as e:
            last_error = str(e)
            time.sleep(2)
            
    return False, last_error

def update_school_homework_detail(row_idx, subject, task, deadline, memo):
    """登録済みの課題内容を上書き修正する関数"""
    try:
        import gspread
        gc = get_gc_client()
        sh = gc.open_by_key(SPREADSHEET_ID)
        ws = sh.worksheet("学校課題管理")
        
        # 列名から正確な位置を特定して更新する（安全な方法）
        headers = ws.row_values(1)
        col_subj = headers.index("教科") + 1 if "教科" in headers else 2
        col_task = headers.index("課題内容") + 1 if "課題内容" in headers else 3
        col_dead = headers.index("提出期限") + 1 if "提出期限" in headers else 4
        col_memo = headers.index("メモ") + 1 if "メモ" in headers else 6
        
        ws.update_cell(row_idx, col_subj, subject)
        ws.update_cell(row_idx, col_task, task)
        
        date_str = deadline.strftime("%Y/%m/%d") if hasattr(deadline, 'strftime') else deadline
        ws.update_cell(row_idx, col_dead, date_str)
        ws.update_cell(row_idx, col_memo, memo)
        
        return True
    except Exception as e:
        print(f"課題詳細の更新エラー: {e}")
        return False

def save_school_work_progress_logs(rows):
    """
    学校ワークの進捗ログを一括保存する
    rows: [ [日時, 生徒ID, 生徒名, 科目, テキスト名, 開始P, 終了P, 担当講師], ... ] の二次元リスト
    """
    if not rows:
        return True
    
    gc = get_gc_client()
    try:
        sh = gc.open_by_key(SPREADSHEET_ID)
        ws = sh.worksheet("学校ワーク進捗ログ")
        # USER_ENTERED を指定することで、数値が文字列として扱われるのを防ぎます
        ws.append_rows(rows, value_input_option="USER_ENTERED")
        return True
    except Exception as e:
        print(f"学校ワーク進捗ログ保存エラー: {e}")
        return False

@st.cache_data(ttl=600, show_spinner=False)
def get_textbook_page_master():
    """
    テキスト情報一覧から、章ごとの開始・終了ページを取得する
    戻り値の例: 
    { 
      "新研究 数学": [ 
        {"chapter": "第1章", "name": "式の計算", "start": 10, "end": 20},
        {"chapter": "第2章", "name": "連立方程式", "start": 21, "end": 35} 
      ] 
    }
    """
    gc = get_gc_client()
    try:
        sh = gc.open_by_key(SPREADSHEET_ID)
        ws = sh.worksheet("テキスト情報一覧")
        data = ws.get_all_records()
        df = pd.DataFrame(data)
        
        # 必要な列があるかチェック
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
                # ページ数を数値として取得
                s_page = int(float(row["開始ページ"]))
                e_page = int(float(row["終了ページ"]))
            except ValueError:
                # ページ数が空欄や文字の場合はスキップ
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
    except Exception as e:
        print(f"テキスト情報一覧マスタ取得エラー: {e}")
        return {}

@st.cache_data(ttl=600)
def load_school_work_logs():
    """学校ワーク進捗ログを全件取得"""
    gc = get_gc_client()
    try:
        sh = gc.open_by_key(SPREADSHEET_ID)
        ws = sh.worksheet("学校ワーク進捗ログ")
        data = ws.get_all_records()
        return pd.DataFrame(data)
    except Exception as e:
        print(f"学校ワーク進捗ログ取得エラー: {e}")
        return pd.DataFrame()

#search_page.py
def delete_specific_log(student_id, student_name, date_str, period, advice_text=""):
    """
    特定の授業ログを削除する。
    アドバイスの文章(advice_text)も条件に加えて、「確実に指定された行」だけを狙い撃ちで消す。
    """
    gc = get_gc_client()
    sh = gc.open_by_key(SPREADSHEET_ID)
    worksheet = sh.worksheet("授業ログ統合")
    
    all_values = worksheet.get_all_values()
    if len(all_values) <= 1:
        return False
        
    # 下から順番に検索していく
    for i in range(len(all_values) - 1, 0, -1):
        row = all_values[i]
        
        # 安全のための長さチェック（11列目までデータがない行は無視）
        if len(row) < 11:
            continue
            
        r_date = str(row[0])
        r_id = str(row[1])
        r_period = str(row[9])
        r_advice = str(row[10]) # 11列目がアドバイス
        
        # 日付、ID、コマが一致するかチェック
        if date_str in r_date and r_id == str(student_id) and r_period == period:
            # さらに「アドバイス内容」も一致するかチェック（これで双子を見分ける！）
            if advice_text == "" or advice_text == r_advice:
                worksheet.delete_rows(i + 1)
                return True
                
    return False

#message_sender.py
def save_message(sender_id, receiver_id, message):
    """メッセージを「連絡_メッセージ」シートに保存する関数"""
    try:
        gc = get_gc_client()
        sh = gc.open_by_key(SPREADSHEET_ID) # ※SPREADSHEET_KEYの部分は、先生の環境に合わせてください
        ws = sh.worksheet("連絡_メッセージ")
        
        now = get_jst_now()
        
        # スプレッドシートの A列〜E列 に合わせて保存
        # E列の「既読」は、送った瞬間は未読なので "False" にしておきます
        ws.append_row([now, sender_id, receiver_id, message, "未読"])
        return True
        
    except Exception as e:
        import streamlit as st
        st.error(f"メッセージの保存に失敗しました: {e}")
        return False

def get_sent_messages(sender_id):
    """自分（sender_id）が送信したメッセージ履歴を取得する"""
    try:
        gc = get_gc_client()
        sh = gc.open_by_key(SPREADSHEET_ID)
        ws = sh.worksheet("連絡_メッセージ")
        all_vals = ws.get_all_values()
        
        sent_msgs = []
        target_id = str(sender_id).strip().lower()
        
        for row in all_vals[1:]: # ヘッダーを飛ばす
            if len(row) >= 2 and str(row[1]).strip().lower() == target_id:
                sent_msgs.append({
                    "送信日時": row[0],
                    "送信者ID": row[1],
                    "受信者ID": row[2],
                    "メッセージ内容": row[3],
                    "状態": row[4] if len(row) >= 5 else "未読" # 🌟 5列目を取得！
                })
        # 新しい順に並び替え
        return sorted(sent_msgs, key=lambda x: x['送信日時'], reverse=True)
    except Exception as e:
        return []

#line_report.py
def get_sent_list(date_str):
    """特定の日の送信済み生徒IDリストを取得する"""
    try:
        import gspread
        gc = get_gc_client()
        sh = gc.open_by_key(SPREADSHEET_ID)
        try:
            ws = sh.worksheet("送信済み履歴")
        except gspread.exceptions.WorksheetNotFound:
            ws = sh.add_worksheet(title="送信済み履歴", rows="1000", cols="2")
            ws.update("A1:B1", [["日付", "生徒ID"]])
            return []
        
        records = ws.get_all_records()
        return [str(r["生徒ID"]) for r in records if str(r["日付"]) == date_str]
    except:
        return []

def update_sent_flag(date_str, student_id, is_sent):
    """送信済みフラグをスプレッドシートに保存/削除する"""
    try:
        import gspread
        gc = get_gc_client()
        sh = gc.open_by_key(SPREADSHEET_ID)
        ws = sh.worksheet("送信済み履歴")
        records = ws.get_all_records()
        
        # 既存の行を探す
        row_idx = None
        for i, r in enumerate(records):
            if str(r["日付"]) == date_str and str(r["生徒ID"]) == str(student_id):
                row_idx = i + 2
                break
        
        if is_sent and not row_idx:
            # チェックされたが履歴にない場合は追加
            ws.append_row([date_str, str(student_id)])
        elif not is_sent and row_idx:
            # チェックが外されたが履歴にある場合は削除
            ws.delete_rows(row_idx)
        return True
    except:
        return False

def save_parent_reply(date_str, student_id, student_name, teacher_name, reaction_type, reply_text):
    """保護者からのLINE返信やリアクションをスプレッドシートに記録する"""
    try:
        import gspread
        import datetime
        gc = get_gc_client()
        sh = gc.open_by_key(SPREADSHEET_ID)
        
        # 🌟 列名は全部で7項目（A列〜G列）
        headers = ["記録日時", "授業日", "生徒ID", "生徒名", "担当講師", "リアクション種別", "返信メモ"]
        
        try:
            ws = sh.worksheet("保護者返信履歴")
        except gspread.exceptions.WorksheetNotFound:
            # シートがなければ自動作成 (余裕を持って10列で作成)
            ws = sh.add_worksheet(title="保護者返信履歴", rows="2000", cols="10")
            ws.update("A1:G1", [headers]) # 🌟 A1からG1までの7列に修正
        
        # 🌟 安全装置：すでにシートが存在していても、1行目が空（列名がない）なら自動作成
        if not ws.row_values(1):
            ws.update("A1:G1", [headers])
            
        now_str = datetime.datetime.now().strftime("%Y/%m/%d %H:%M:%S")
        ws.append_row([now_str, date_str, str(student_id), student_name, teacher_name, reaction_type, reply_text])
        return True
    except:
        return False

@st.cache_data(ttl=3600, show_spinner=False)
def load_parent_reply_data():
    """保護者からの返信・リアクション履歴をすべて取得する"""
    try:
        import gspread
        gc = get_gc_client()
        sh = gc.open_by_key(SPREADSHEET_ID)
        ws = sh.worksheet("保護者返信履歴")
        records = ws.get_all_records()
        return pd.DataFrame(records)
    except:
        return pd.DataFrame()

#textbook_manager.py
@st.cache_data(ttl=600, show_spinner=False)
def get_textbook_master_raw():
    """テキスト情報一覧の生データ（DataFrame）を取得する"""
    try:
        gc = get_gc_client()
        sh = gc.open_by_key(SPREADSHEET_ID)
        ws = sh.worksheet("テキスト情報一覧")
        # numericise_ignore をつけて 0落ち を防ぐ
        records = ws.get_all_records(numericise_ignore=["all"])
        return pd.DataFrame(records)
    except Exception as e:
        print(f"テキスト情報一覧の生データ取得エラー: {e}")
        return pd.DataFrame()

def update_textbook_master_bulk(df_new):
    """テキスト情報一覧を丸ごと上書き更新する"""
    try:
        gc = get_gc_client()
        sh = gc.open_by_key(SPREADSHEET_ID)
        ws = sh.worksheet("テキスト情報一覧")
        
        # 既存のデータをクリア
        ws.clear()
        
        # DataFrameをリストのリスト（二次元配列）に変換
        header = df_new.columns.values.tolist()
        values = df_new.fillna("").values.tolist()
        data_to_write = [header] + values
        
        # 一括書き込み
        ws.update(values=data_to_write, range_name="A1", value_input_option="USER_ENTERED")
        
        get_textbook_master_raw.clear()
        
        return True
    except Exception as e:
        print(f"テキスト情報一覧の一括更新エラー: {e}")
        return False

#my_salary.py
@st.cache_data(ttl=3600, show_spinner=False)
def load_published_salary():
    """先生用のページで公開済みの給与データを読み込む"""
    try:
        gc = get_gc_client()
        # 👇 読み込み処理をすべて try の中に入れるのが最大のポイント！
        sh = gc.open_by_key(SPREADSHEET_ID) 
        ws = sh.worksheet("公開給与")
        return pd.DataFrame(ws.get_all_records())
        
    except Exception as e:
        # 🌟 もしシートが無い、APIエラーが起きたなどの場合はすべてここで受け止める
        st.error("⚠️ 給与データの読み込みに失敗しました。スプレッドシートのIDや共有設定を確認してください。")
        return pd.DataFrame() # 空のデータを返して連鎖エラーを防ぐ

#account_manager.py
def add_new_account(user_id, password, teacher_name, role):
    """新しいアカウントをスプレッドシートに追加する"""
    gc = get_gc_client()
    try:
        sh = gc.open_by_key(SPREADSHEET_ID)
        ws = sh.worksheet("設定_アカウント") # 👈 実際のアカウント管理シート名に合わせてください
        ws.append_row([user_id, password, teacher_name, role])
        return True
    except Exception as e:
        import streamlit as st
        st.error(f"🚨 アカウントの保存に失敗しました: {e}")
        return False

def delete_account(user_id):
    """
    指定されたユーザーIDのスプレッドシート行を削除する。
    """
    try:
        gc = get_gc_client()
        sh = gc.open_by_key(SPREADSHEET_ID)
        
        ws = sh.worksheet("設定_アカウント") 
        
        try:
            # 1列目（A列）からユーザーIDを検索
            cell = ws.find(user_id, in_column=1)
            # 見つかったらその行をごっそり削除
            ws.delete_rows(cell.row)
            return True
        except gspread.exceptions.CellNotFound:
            # 万が一IDが見つからなかった場合
            print(f"ユーザーID '{user_id}' が見つかりませんでした。")
            return False
            
    except Exception as e:
        print(f"アカウント削除エラー: {e}")
        return False

def update_account_role(user_id, new_role):
    """
    指定したユーザーIDの権限（role）を更新する裏方関数
    """
    gc = get_gc_client()
    try:
        sh = gc.open_by_key(SPREADSHEET_ID)
        ws = sh.worksheet("設定_アカウント")  
        all_values = ws.get_all_values()
        
        if len(all_values) <= 1:
            return False
            
        header = all_values[0]
        
        try:
            # 🌟 ここを "ユーザーID" から "ID" に修正しました！
            id_idx = header.index("ID") 
            role_idx = header.index("権限")
        except ValueError:
            print("列名が見つかりません。「ID」または「権限」の列が存在するか確認してください。")
            return False
        
        # 該当するユーザーIDを探して、権限のマスだけを上書き
        for i in range(1, len(all_values)):
            if str(all_values[i][id_idx]) == str(user_id):
                ws.update_cell(i + 1, role_idx + 1, new_role)
                return True
                
        return False # 見つからなかった場合
    except Exception as e:
        print(f"アカウント権限更新エラー: {e}")
        return False

#tuition_dashboard.py
@st.cache_data(ttl=3600)
def load_billing_data(year_month):
    """指定した年月の請求データを取得する"""
    gc = get_gc_client()
    sh = gc.open_by_key(SPREADSHEET_ID)
    
    try:
        worksheet = sh.worksheet("請求管理")
    except gspread.exceptions.WorksheetNotFound:
        return pd.DataFrame()
        
    records = worksheet.get_all_records()
    df = pd.DataFrame(records)
    
    if not df.empty and '年月' in df.columns:
        ym_no_zero = year_month.replace("年0", "年") 
        filtered_df = df[(df['年月'] == year_month) | (df['年月'] == ym_no_zero)]
        return filtered_df
        
    return pd.DataFrame()

def save_billing_data(year_month, edited_df):
    """請求データを保存（上書き）する"""
    import pandas as pd
    gc = get_gc_client()
    sh = gc.open_by_key(SPREADSHEET_ID)
    worksheet = sh.worksheet("請求管理")
    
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
    worksheet.update([df_final.columns.values.tolist()] + df_final.values.tolist())
    return True

def load_price_master():
    """料金マスタを読み込み、データの型を整えて取得する"""
    df = pd.DataFrame() 
    gc = get_gc_client()
    sh = gc.open_by_key(SPREADSHEET_ID)
    ws = sh.worksheet("料金マスタ")
    
    data = ws.get_all_records()
    df = pd.DataFrame(data)
    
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
        gc = get_gc_client()
        sh = gc.open_by_key(SPREADSHEET_ID)
        try:
            ws = sh.worksheet("月別売上推移")
        except gspread.exceptions.WorksheetNotFound:
            ws = sh.add_worksheet(title="月別売上推移", rows="100", cols="2")
            ws.update("A1:B1", [["年月", "合計請求額"]])
        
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
        gc = get_gc_client()
        sh = gc.open_by_key(SPREADSHEET_ID)
        ws = sh.worksheet("月別売上推移")
        return pd.DataFrame(ws.get_all_records())
    except:
        return pd.DataFrame()

#salary_dashboard.py
def load_instructor_master():
    """
    スプレッドシートの「講師マスタ」シートのデータを読み込む
    """
    try:
        gc = get_gc_client()
        sh = gc.open_by_key(SPREADSHEET_ID)
        
        ws = sh.worksheet("講師マスタ")
        records = ws.get_all_records()
        
        return pd.DataFrame(records)
    except Exception as e:
        print(f"講師マスタ読み込みエラー: {e}")
        return pd.DataFrame(columns=["講師名", "1:1単価", "1:2単価", "1:3単価", "交通費", "役職手当"])

def _sanitize_cell_value(val):
    """NaN や NumPy型を Google Sheets API に安全に渡せる Python 標準型へ変換する"""
    import pandas as pd
    if val is None or pd.isna(val):
        return ""
    if hasattr(val, "item"):
        val = val.item()
    if isinstance(val, float) and (val != val or val in (float("inf"), float("-inf"))):
        return ""
    return val

def update_instructor_master(df_updated):
    """画面上で編集されたデータフレームを「講師マスタ」シートに安全に上書き保存する"""
    import pandas as pd
    import streamlit as st

    if df_updated is None or not isinstance(df_updated, pd.DataFrame) or df_updated.empty:
        print("講師マスタ更新中止: 空のデータフレームでは上書きしません。")
        return False

    try:
        headers = [str(c) for c in df_updated.columns.tolist()]
        rows = [
            [_sanitize_cell_value(v) for v in row]
            for row in df_updated.values.tolist()
        ]
        data_to_write = [headers] + rows

        gc = get_gc_client()
        sh = gc.open_by_key(SPREADSHEET_ID)
        ws = sh.worksheet("講師マスタ")

        old_row_count = len(ws.get_all_values())
        ws.update(range_name='A1', values=data_to_write, value_input_option='USER_ENTERED')

        # 書き込み成功後、行が減っていた場合のみ余った下段をクリア
        new_row_count = len(data_to_write)
        if old_row_count > new_row_count:
            ws.batch_clear([f"A{new_row_count + 1}:ZZ{old_row_count}"])

        st.cache_data.clear()
        return True
    except Exception as e:
        print(f"講師マスタ更新エラー: {e}")
        return False

def append_instructor_master(instructor_name):
    """新規アカウント作成用：既存データを一切消さず「講師マスタ」の末尾に1行だけ追記する"""
    import streamlit as st

    try:
        target_name = str(instructor_name).strip()
        if not target_name:
            return False

        gc = get_gc_client()
        sh = gc.open_by_key(SPREADSHEET_ID)
        ws = sh.worksheet("講師マスタ")

        headers = [str(h).strip() for h in ws.row_values(1)]
        if "講師名" not in headers:
            print("講師マスタ追記中止: 1行目に「講師名」列が見つかりません。")
            return False

        name_col_idx = headers.index("講師名") + 1
        existing_names = [str(n).strip() for n in ws.col_values(name_col_idx)[1:]]
        if target_name in existing_names:
            return True

        default_values = {
            "講師名": target_name,
            "1:1単価": 1875,
            "1:2単価": 1950,
            "1:3単価": 2100,
            "交通費": 0,
            "役職手当": 0,
        }
        new_row = [default_values.get(col, "") for col in headers]
        ws.append_row(new_row, value_input_option="USER_ENTERED")

        st.cache_data.clear()
        return True
    except Exception as e:
        print(f"講師マスタ追記エラー: {e}")
        return False

def publish_salary_data(year_month, df_summary):
    """計算済みの給与データを「公開給与」シートに保存（上書き）する"""
    try:
        import pandas as pd
        gc = get_gc_client()
        sh = gc.open_by_key(SPREADSHEET_ID)
        
        # 🌟 1. シートの存在確認（なければ作成、あれば取得）
        try:
            worksheet = sh.worksheet("公開給与")
        except gspread.exceptions.WorksheetNotFound:
            # シートがない場合は新規作成（1行目にヘッダーを自動で入れる）
            worksheet = sh.add_worksheet(title="公開給与", rows="100", cols="20")
        
        # 🌟 2. 既存の全データを取得
        all_data = worksheet.get_all_records()
        df_all = pd.DataFrame(all_data)
        
        # 🌟 3. 保存するデータに「年月」列を追加
        df_to_save = df_summary.copy()
        # 既存の「年月」列があれば一旦削除して、最新のものを先頭に差し込む
        if '年月' in df_to_save.columns:
            df_to_save = df_to_save.drop(columns=['年月'])
        df_to_save.insert(0, '年月', year_month)
        
        # 🌟 4. 重複上書きロジック
        if not df_all.empty and '年月' in df_all.columns:
            # 今回保存する月「以外」のデータを残す
            df_keep = df_all[df_all['年月'] != year_month]
            # 残した過去データと、今回の新しいデータを合体
            df_final = pd.concat([df_keep, df_to_save], ignore_index=True)
        else:
            df_final = df_to_save
            
        # 🌟 5. 【最重要】NaN（欠損値）を空文字("")に変換
        # これがないと Google Sheets API は高確率でエラーになります
        df_final = df_final.fillna("")
        
        # 全データが空の場合の安全策
        if df_final.empty:
            return False

        # 🌟 6. スプレッドシートへの書き込み
        worksheet.clear()
        # カラム名とデータを合体させて更新
        data_to_upload = [df_final.columns.values.tolist()] + df_final.values.tolist()
        worksheet.update(values=data_to_upload, range_name="A1")
        
        return True
        
    except Exception as e:
        import streamlit as st
        # 詳細なエラー内容をコンソール（またはログ）に出力
        print(f"給与公開エラー詳細: {e}")
        return False

def load_salary_data(month):
    """
    「公開給与」シートから指定された年月の給与データだけを取得する関数
    """
    try:
        import pandas as pd
        import gspread
        gc = get_gc_client()
        sh = gc.open_by_key(SPREADSHEET_ID)
        
        # 1. シートの存在確認
        try:
            worksheet = sh.worksheet("公開給与")
        except gspread.exceptions.WorksheetNotFound:
            # まだ一度も給与ダッシュボードで「公開」ボタンが押されていない（シートが無い）場合は空っぽで返す
            return pd.DataFrame()
            
        # 2. データの取得
        all_data = worksheet.get_all_records()
        if not all_data:
            return pd.DataFrame()
            
        df_all = pd.DataFrame(all_data)
        
        # 3. 指定された「年月」のデータだけを絞り込んで返す
        if '年月' in df_all.columns:
            df_filtered = df_all[df_all['年月'] == month].copy()
            return df_filtered
        else:
            return pd.DataFrame()
            
    except Exception as e:
        print(f"給与データ読み込みエラー: {e}")
        import pandas as pd
        return pd.DataFrame()

#profit_loss_dashboard.py
def load_fixed_costs():
    """固定費（家賃など）を読み込む"""
    gc = get_gc_client()
    sh = gc.open_by_key(SPREADSHEET_ID)
    
    try:
        worksheet = sh.worksheet("固定費設定")
    except gspread.exceptions.WorksheetNotFound:
        return pd.DataFrame(columns=["項目", "金額"])
        
    return pd.DataFrame(worksheet.get_all_records())

def update_fixed_costs_in_sheet(updated_df):
    """固定費設定シートを上書き更新する関数"""
    try:
        gc = get_gc_client()
        sh = gc.open_by_key(SPREADSHEET_ID)
        try:
            ws = sh.worksheet("固定費設定")
        except gspread.exceptions.WorksheetNotFound:
            ws = sh.add_worksheet(title="固定費設定", rows="100", cols="2")
        
        ws.clear()
        if not updated_df.empty:
            # ヘッダーを追加してデータを書き込む
            data = [["項目", "金額"]] + updated_df.values.tolist()
            ws.update("A1", data)
        else:
            # データが空になった場合はヘッダーだけ残す
            ws.update("A1:B1", [["項目", "金額"]])
        return True
    except Exception as e:
        print(f"固定費の更新エラー: {e}")
        return False
