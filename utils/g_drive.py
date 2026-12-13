# utils/g_drive.py

import streamlit as st
import json
import base64
import datetime
import re
import io
import requests
from concurrent.futures import ThreadPoolExecutor
from google.oauth2.service_account import Credentials
from google.auth.transport.requests import Request
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseUpload

from utils.config import GDRIVE_MAIN_FOLDER_ID, GDRIVE_GAS_WEBHOOK_URL

SCOPES = ['https://www.googleapis.com/auth/drive']
LIBRARY_ROOT_NAME = "00_教材クラウド書庫"


def _get_credentials():
    """サービスアカウントの認証情報を生成する"""
    secret_dict = json.loads(st.secrets["gcp_service_account_json"])
    return Credentials.from_service_account_info(secret_dict, scopes=SCOPES)


def get_drive_service():
    """Google Drive APIに接続する"""
    creds = _get_credentials()
    return build('drive', 'v3', credentials=creds)


# ==========================================
# 🚀 高速一括取得＆当日答案チェック用 関数群
# ==========================================

@st.cache_data(ttl=3600, show_spinner=False)
def get_all_student_folders_map():
    """
    大元フォルダ直下の全生徒フォルダを一括取得し、名前⇔IDの双方向マップを返す。
    （生徒ループごとにDrive APIを叩くのを防ぎ、超高速化する）
    """
    by_name = {}
    by_id = {}
    try:
        service = get_drive_service()
        query = (
            f"'{GDRIVE_MAIN_FOLDER_ID}' in parents "
            "and mimeType='application/vnd.google-apps.folder' "
            "and trashed=false"
        )
        page_token = None
        while True:
            results = service.files().list(
                q=query,
                spaces='drive',
                fields='nextPageToken, files(id, name)',
                pageSize=1000,
                pageToken=page_token
            ).execute()
            for f in results.get('files', []):
                fname = f.get('name', '')
                fid = f.get('id', '')
                if not fname or not fid:
                    continue
                if fname in ('gomi', LIBRARY_ROOT_NAME):
                    continue
                by_name[fname] = fid
                by_id[fid] = fname
            page_token = results.get('nextPageToken')
            if not page_token:
                break
    except Exception as e:
        print(f"生徒フォルダ一括取得エラー: {e}")

    return {"by_name": by_name, "by_id": by_id}


def resolve_student_folder_id(student_id, student_name, folder_map=None):
    """キャッシュ済みマップから生徒フォルダIDを即時解決する（完全一致→ID前方一致）"""
    if folder_map is None:
        folder_map = get_all_student_folders_map()
    by_name = folder_map.get("by_name", {})

    sid = str(student_id).strip()
    sname = str(student_name).strip()
    exact_name = f"{sid}_{sname}"
    if exact_name in by_name:
        return by_name[exact_name]

    # 生徒名のスペース差などを吸収するため、通常IDなら前方一致でフォールバック
    if sid and sid.upper() not in ("TRIAL", "NEW", "NAN", "NONE", "未設定"):
        prefix = f"{sid}_"
        for fname, fid in by_name.items():
            if fname.startswith(prefix):
                return fid
    return None


def _extract_date_from_filename(filename):
    """
    ファイル名から YYYYMMDD / YYYY-MM-DD / YYYY_MM_DD 形式の日付を抽出し、
    "YYYY-MM-DD" 形式で返す。日付がない・無効な日付の場合は None を返す。
    """
    if not filename:
        return None
    m = re.search(
        r'(?<!\d)(20\d{2})[-_/]?(0[1-9]|1[0-2])[-_/]?(0[1-9]|[12]\d|3[01])(?!\d)',
        str(filename)
    )
    if not m:
        return None
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    try:
        return datetime.date(y, mo, d).strftime("%Y-%m-%d")
    except ValueError:
        return None


def _get_jst_date_str(iso_str):
    """DriveのUTC ISO時刻を日本時間の YYYY-MM-DD に変換する"""
    if not iso_str:
        return None
    try:
        dt = datetime.datetime.fromisoformat(str(iso_str).replace("Z", "+00:00"))
        jst = datetime.timezone(datetime.timedelta(hours=9))
        return dt.astimezone(jst).strftime("%Y-%m-%d")
    except Exception:
        return None


@st.cache_data(ttl=120, show_spinner=False)
def get_daily_uploaded_files_by_folder(date_str):
    """
    指定日（YYYY/MM/DD または YYYY-MM-DD）に該当するファイルを1回のクエリで取得し、
    生徒フォルダIDごとに振り分けて返す。
    - ファイル名に日付（20261212 / 2026-12-12 / 2026_12_12）がある場合は、その日付を優先する
    - ファイル名に日付がない場合は、Driveのアップロード日（JST）で判定する
    """
    files_by_folder = {}
    try:
        folder_map = get_all_student_folders_map()
        valid_folder_ids = folder_map.get("by_id", {})
        if not valid_folder_ids:
            return files_by_folder

        iso_date = str(date_str).replace("/", "-").strip()
        compact_date = iso_date.replace("-", "")
        underscore_date = iso_date.replace("-", "_")

        start_iso = f"{iso_date}T00:00:00+09:00"
        end_iso = f"{iso_date}T23:59:59+09:00"

        service = get_drive_service()
        query = (
            "("
            f"(createdTime >= '{start_iso}' and createdTime <= '{end_iso}') "
            f"or name contains '{compact_date}' "
            f"or name contains '{iso_date}' "
            f"or name contains '{underscore_date}'"
            ") "
            "and mimeType != 'application/vnd.google-apps.folder' "
            "and trashed = false"
        )

        seen_file_ids = set()
        page_token = None
        while True:
            results = service.files().list(
                q=query,
                spaces='drive',
                fields='nextPageToken, files(id, name, parents, webViewLink, createdTime, thumbnailLink, mimeType)',
                orderBy='createdTime asc',
                pageSize=500,
                pageToken=page_token
            ).execute()
            for f in results.get('files', []):
                fid = f.get("id", "")
                if not fid or fid in seen_file_ids:
                    continue

                fname = f.get("name", "")
                created_time = f.get("createdTime", "")

                # ファイル名に日付があればそれを採用、なければアップロード日(JST)を採用
                file_date = _extract_date_from_filename(fname)
                effective_date = file_date if file_date else _get_jst_date_str(created_time)
                if effective_date != iso_date:
                    continue

                parents = f.get('parents', [])
                for pid in parents:
                    if pid in valid_folder_ids:
                        seen_file_ids.add(fid)
                        files_by_folder.setdefault(pid, []).append({
                            "id": fid,
                            "name": fname,
                            "webViewLink": f.get("webViewLink", ""),
                            "createdTime": created_time,
                            "thumbnailLink": f.get("thumbnailLink", ""),
                            "mimeType": f.get("mimeType", "")
                        })
                        break
            page_token = results.get('nextPageToken')
            if not page_token:
                break
    except Exception as e:
        print(f"当日アップロードファイル一括取得エラー: {e}")

    return files_by_folder


@st.cache_data(ttl=600, show_spinner=False)
def fetch_thumbnails_batch(file_items_tuple, size=500):
    """
    (file_id, thumbnail_link) のタプル一覧から軽量サムネイルを並列取得する。
    幅500px程度に抑えることで、氏名・点数の視認性と高速表示を両立する。
    """
    if not file_items_tuple:
        return {}

    thumb_bytes_map = {}
    try:
        creds = _get_credentials()
        creds.refresh(Request())
        headers = {"Authorization": f"Bearer {creds.token}"}

        def _fetch_one(item):
            fid, raw_url = item
            if not raw_url:
                return fid, None
            # DriveのサムネイルURL末尾 (=s220 等) を指定サイズへ変更
            url = re.sub(r'=s\d+$', f'=s{size}', raw_url)
            try:
                resp = requests.get(url, headers=headers, timeout=8)
                if resp.status_code == 200 and resp.content:
                    return fid, resp.content
            except Exception as e:
                print(f"サムネイル取得エラー ({fid}): {e}")
            return fid, None

        with ThreadPoolExecutor(max_workers=8) as executor:
            for fid, content in executor.map(_fetch_one, file_items_tuple):
                if content:
                    thumb_bytes_map[fid] = content
    except Exception as e:
        print(f"サムネイル一括取得エラー: {e}")

    return thumb_bytes_map


def clear_daily_drive_cache():
    """当日答案チェック用のDriveキャッシュだけをピンポイントでクリアする"""
    get_all_student_folders_map.clear()
    get_daily_uploaded_files_by_folder.clear()
    fetch_thumbnails_batch.clear()


# ==========================================
# 📁 既存機能（フォルダ取得・アップロード・削除）
# ==========================================

def get_student_folder_id(student_id, student_name):
    """生徒専用のフォルダを探す（キャッシュ優先→なければ直接検索）"""
    cached_id = resolve_student_folder_id(student_id, student_name)
    if cached_id:
        return cached_id

    service = get_drive_service()
    folder_name = f"{student_id}_{student_name}"

    query = f"'{GDRIVE_MAIN_FOLDER_ID}' in parents and name='{folder_name}' and mimeType='application/vnd.google-apps.folder' and trashed=false"
    results = service.files().list(q=query, spaces='drive', fields='files(id, name)').execute()
    items = results.get('files', [])

    if items:
        return items[0]['id']
    return None


def get_or_create_student_folder(student_id, student_name):
    """LINE送信用：フォルダIDを取得するラッパー関数"""
    return get_student_folder_id(student_id, student_name)


def upload_image_to_drive(student_id, student_name, file_name, file_bytes, mime_type):
    """GAS（ウェブアプリ）を経由して画像をアップロードする"""
    try:
        b64_data = base64.b64encode(file_bytes).decode('utf-8')

        payload = {
            "studentId": student_id,
            "studentName": student_name,
            "fileName": file_name,
            "mimeType": mime_type,
            "fileData": b64_data
        }

        response = requests.post(GDRIVE_GAS_WEBHOOK_URL, json=payload)
        result = response.json()

        if result.get("success"):
            get_daily_uploaded_files_by_folder.clear()
            return True, result.get("url")
        else:
            return False, result.get("error")

    except Exception as e:
        print(f"Driveアップロードエラー: {e}")
        return False, str(e)


def list_student_images(student_id, student_name):
    """生徒のフォルダ内の画像一覧を取得する"""
    try:
        student_folder_id = get_student_folder_id(student_id, student_name)
        if not student_folder_id:
            return []

        service = get_drive_service()
        query = f"'{student_folder_id}' in parents and trashed=false"
        results = service.files().list(
            q=query,
            spaces='drive',
            fields='files(id, name, webViewLink, createdTime, thumbnailLink)',
            orderBy='createdTime desc'
        ).execute()

        return results.get('files', [])
    except Exception as e:
        print(f"画像リスト取得エラー: {e}")
        return []


# ==========================================
# 🗑️ 画像を「gomi」フォルダへ移動する関数群
# ==========================================

def get_or_create_gomi_folder(service):
    """大元フォルダの中に「gomi」フォルダがあるか探し、なければ作成してIDを返す"""
    query = f"'{GDRIVE_MAIN_FOLDER_ID}' in parents and name='gomi' and mimeType='application/vnd.google-apps.folder' and trashed=false"
    results = service.files().list(q=query, spaces='drive', fields='files(id, name)').execute()
    items = results.get('files', [])

    if items:
        return items[0]['id']

    folder_metadata = {
        'name': 'gomi',
        'mimeType': 'application/vnd.google-apps.folder',
        'parents': [GDRIVE_MAIN_FOLDER_ID]
    }
    folder = service.files().create(body=folder_metadata, fields='id').execute()
    return folder.get('id')


def delete_file_from_drive(file_id):
    """指定されたファイルIDの画像を元の生徒フォルダから除外し、「gomi」フォルダへ移動する"""
    try:
        service = get_drive_service()
        gomi_folder_id = get_or_create_gomi_folder(service)
        file_info = service.files().get(fileId=file_id, fields='parents').execute()
        previous_parents = ",".join(file_info.get('parents', []))

        if previous_parents:
            service.files().update(
                fileId=file_id,
                addParents=gomi_folder_id,
                removeParents=previous_parents,
                fields='id, parents'
            ).execute()
        else:
            service.files().update(
                fileId=file_id,
                addParents=gomi_folder_id,
                fields='id, parents'
            ).execute()

        get_daily_uploaded_files_by_folder.clear()
        return True

    except Exception as e:
        print(f"Drive画像移動（gomi）エラー: {e}")
        try:
            service.files().update(fileId=file_id, body={'trashed': True}).execute()
            get_daily_uploaded_files_by_folder.clear()
            return True
        except Exception as e2:
            print(f"Drive画像ゴミ箱移動エラー: {e2}")
            return False


# ==========================================
# 📚 クラウド教材書庫（Library）用 関数群
# ==========================================

def get_or_create_folder(service, parent_id, folder_name):
    """指定した親フォルダの中に、特定の名前のフォルダがあるか探し、なければ作成する"""
    query = f"'{parent_id}' in parents and name='{folder_name}' and mimeType='application/vnd.google-apps.folder' and trashed=false"
    results = service.files().list(q=query, spaces='drive', fields='files(id, name)').execute()
    items = results.get('files', [])

    if items:
        return items[0]['id']

    folder_metadata = {
        'name': folder_name,
        'mimeType': 'application/vnd.google-apps.folder',
        'parents': [parent_id]
    }
    folder = service.files().create(body=folder_metadata, fields='id').execute()
    return folder.get('id')


def upload_library_file(category_name, sub_category_name, chapter_name, file_name, file_bytes, mime_type):
    """
    書庫にPDFをアップロードする（GAS経由版・容量エラー回避）
    構成: 00_教材クラウド書庫 > [category] > [sub_category] > [chapter(任意)] > PDF
    """
    try:
        service = get_drive_service()
        root_lib_id = get_or_create_folder(service, GDRIVE_MAIN_FOLDER_ID, LIBRARY_ROOT_NAME)
        cat_id = get_or_create_folder(service, root_lib_id, category_name)
        sub_cat_id = get_or_create_folder(service, cat_id, sub_category_name)

        parent_for_file = sub_cat_id
        if chapter_name and str(chapter_name).strip() != "":
            chap_id = get_or_create_folder(service, sub_cat_id, str(chapter_name).strip())
            parent_for_file = chap_id

        b64_data = base64.b64encode(file_bytes).decode('utf-8')
        payload = {
            "targetFolderId": parent_for_file,
            "fileName": file_name,
            "mimeType": mime_type,
            "fileData": b64_data,
            "studentId": "LIBRARY",
            "studentName": "LIBRARY"
        }

        response = requests.post(GDRIVE_GAS_WEBHOOK_URL, json=payload)
        result = response.json()

        if result.get("success"):
            return True, result.get("url")
        else:
            return False, result.get("error")

    except Exception as e:
        print(f"書庫アップロードエラー(GAS経由): {e}")
        return False, str(e)


def list_library_folders(category_name, sub_category_name):
    """指定したテキスト（サブカテゴリ）配下にある「章・回」のフォルダ一覧を取得する"""
    try:
        service = get_drive_service()
        root_lib_id = get_or_create_folder(service, GDRIVE_MAIN_FOLDER_ID, LIBRARY_ROOT_NAME)
        cat_id = get_or_create_folder(service, root_lib_id, category_name)
        sub_cat_id = get_or_create_folder(service, cat_id, sub_category_name)

        query = f"'{sub_cat_id}' in parents and mimeType='application/vnd.google-apps.folder' and trashed=false"
        results = service.files().list(q=query, spaces='drive', fields='files(id, name)', orderBy='name').execute()

        return [f['name'] for f in results.get('files', [])]
    except Exception as e:
        print(f"フォルダ一覧取得エラー: {e}")
        return []


def list_library_files(category_name, sub_category_name, chapter_name=None):
    """指定した場所のPDF一覧を取得する（ファイルのみ）"""
    try:
        service = get_drive_service()
        root_lib_id = get_or_create_folder(service, GDRIVE_MAIN_FOLDER_ID, LIBRARY_ROOT_NAME)
        cat_id = get_or_create_folder(service, root_lib_id, category_name)
        sub_cat_id = get_or_create_folder(service, cat_id, sub_category_name)

        parent_for_file = sub_cat_id
        if chapter_name and str(chapter_name).strip() != "" and chapter_name != "-- 直下のファイル --":
            parent_for_file = get_or_create_folder(service, sub_cat_id, chapter_name)

        query = f"'{parent_for_file}' in parents and mimeType!='application/vnd.google-apps.folder' and trashed=false"
        results = service.files().list(
            q=query,
            spaces='drive',
            fields='files(id, name, webViewLink)',
            orderBy='name'
        ).execute()

        return results.get('files', [])
    except Exception as e:
        print(f"書庫ファイル取得エラー: {e}")
        return []


def delete_library_file(file_id):
    """GASに「このファイルを削除（gomiへ移動）して」とお願いする"""
    try:
        payload = {
            "action": "deleteFile",
            "fileId": file_id
        }

        response = requests.post(GDRIVE_GAS_WEBHOOK_URL, json=payload)
        result = response.json()

        if result.get("success"):
            return True, "削除成功"
        else:
            return False, result.get("error")

    except Exception as e:
        print(f"ファイル削除エラー(GAS経由): {e}")
        return False, str(e)