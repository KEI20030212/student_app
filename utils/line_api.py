# utils/line_api.py

import streamlit as st
import requests

LINE_PUSH_ENDPOINT = "https://api.line.me/v2/bot/message/push"
MAX_TEXT_LENGTH = 4900  # LINEの上限5,000文字に対して安全マージンを確保


def get_line_tokens_map():
    """st.secrets の [LINE_TOKENS] から {校舎名: チャネルアクセストークン} を安全に取得する"""
    try:
        tokens = st.secrets.get("LINE_TOKENS", {})
        if tokens:
            return {str(k).strip(): str(v).strip() for k, v in tokens.items() if str(v).strip()}
    except Exception:
        pass
    return {}


def get_branch_line_token(branch_name):
    """指定された校舎名に対応する公式LINEチャネルアクセストークンを返す"""
    tokens_map = get_line_tokens_map()
    return tokens_map.get(str(branch_name).strip(), "")


def _split_message_for_line(text, max_len=MAX_TEXT_LENGTH):
    """長文をLINEの1吹き出し上限以内に改行位置で分割する（最大5吹き出し）"""
    text = str(text or "").strip()
    if not text:
        return []
    if len(text) <= max_len:
        return [text]

    chunks = []
    remaining = text
    while remaining and len(chunks) < 5:
        if len(remaining) <= max_len:
            chunks.append(remaining)
            break
        split_at = remaining.rfind("\n", 0, max_len)
        if split_at <= 0:
            split_at = max_len
        chunks.append(remaining[:split_at].strip())
        remaining = remaining[split_at:].strip()
    return chunks


def _translate_line_error(status_code, body_text):
    """LINE API のHTTPエラーを運用者向けに分かりやすく変換する"""
    if status_code == 400:
        return "リクエスト不正（LINEユーザーIDの形式誤り、または空メッセージの可能性があります）"
    if status_code == 401:
        return "認証エラー（Secretsのチャネルアクセストークンが無効、または期限切れです）"
    if status_code == 403:
        return "権限エラー（対象アカウントでMessaging API送信が許可されていません）"
    if status_code == 429:
        return "送信上限到達（この校舎の公式LINEの月間メッセージ通数上限に達しました）"
    if status_code >= 500:
        return f"LINEサーバー側の一時エラー（HTTP {status_code}）。少し待って再試行してください。"
    return f"HTTP {status_code}: {body_text[:150]}"


def send_line_push_message(branch_name, line_user_ids, message_text):
    """
    校舎別の公式LINEアカウントから、指定された保護者（単数または複数ID）へプッシュ送信する。
    戻り値: (success: bool, detail_message: str)
    """
    token = get_branch_line_token(branch_name)
    if not token:
        return False, f"⚠️ Secrets の [LINE_TOKENS] に「{branch_name}」のトークンが未設定です。"

    if isinstance(line_user_ids, str):
        id_list = [x.strip() for x in line_user_ids.replace("、", ",").replace("\n", ",").split(",") if x.strip()]
    else:
        id_list = [str(x).strip() for x in (line_user_ids or []) if str(x).strip()]

    valid_ids = [uid for uid in id_list if uid.startswith("U") and len(uid) >= 20]
    if not valid_ids:
        return False, "⚠️ 有効な LINEユーザーID（Uから始まるID）が生徒マスタに登録されていません。"

    chunks = _split_message_for_line(message_text)
    if not chunks:
        return False, "⚠️ 送信する本文が空です。"

    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {token}"
    }
    messages_payload = [{"type": "text", "text": chunk} for chunk in chunks]

    failed_details = []
    sent_count = 0

    for uid in valid_ids:
        payload = {
            "to": uid,
            "messages": messages_payload
        }
        try:
            resp = requests.post(LINE_PUSH_ENDPOINT, headers=headers, json=payload, timeout=15)
            if resp.status_code == 200:
                sent_count += 1
            else:
                err_msg = _translate_line_error(resp.status_code, resp.text)
                failed_details.append(f"{uid[:8]}...: {err_msg}")
        except requests.exceptions.Timeout:
            failed_details.append(f"{uid[:8]}...: 通信タイムアウト")
        except Exception as e:
            failed_details.append(f"{uid[:8]}...: {str(e)}")

    if failed_details:
        if sent_count > 0:
            return False, f"⚠️ 一部送信失敗（成功 {sent_count}件 / 失敗 {len(failed_details)}件）: " + " / ".join(failed_details)
        return False, "❌ LINE送信失敗: " + " / ".join(failed_details)

    return True, f"✅ {branch_name}の公式LINEから送信完了（{sent_count}宛先）"