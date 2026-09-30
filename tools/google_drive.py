import html
import json
import logging
import os
import sqlite3
import uuid

import requests
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

import util.config as config

ROOT_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

TOKEN_FILE = os.path.join(ROOT_DIR, 'token.json')

# Drive scopes a token may be created with. The full 'drive' scope allows
# deleting the owner's existing files; 'drive.readonly' is accepted for
# read-only setups. Anything else means the token predates Drive access.
DRIVE_SCOPES = (
  'https://www.googleapis.com/auth/drive',
  'https://www.googleapis.com/auth/drive.readonly',
)

GOOGLE_DOC_MIME = 'application/vnd.google-apps.document'
TEXT_MIMES = ('text/plain', 'text/csv', 'text/markdown', 'application/json')

_READ_TRUNCATE = 4000


def _load_credentials():
  """Load and refresh OAuth credentials from token.json.

  Returns (credentials, error_message). error_message is None on success.
  """
  if not os.path.exists(TOKEN_FILE):
    return None, "Drive API error: No valid credentials. Please run setup_auth.py to authenticate."

  try:
    creds = Credentials.from_authorized_user_file(TOKEN_FILE)
  except Exception as e:
    logging.error(f"Failed to load Drive credentials: {e}")
    return None, "Drive API error: Failed to load credentials. Please run setup_auth.py to authenticate."

  if not creds or not creds.valid:
    if creds and creds.expired and creds.refresh_token:
      try:
        creds.refresh(Request())
        with open(TOKEN_FILE, 'w') as f:
          f.write(creds.to_json())
      except Exception:
        return None, "Drive API error: Token expired and refresh failed. Please re-auth by running setup_auth.py."
    else:
      return None, "Drive API error: No valid credentials. Please run setup_auth.py to authenticate."

  if not any(scope in (creds.scopes or []) for scope in DRIVE_SCOPES):
    return None, ("Drive API error: Token is missing the Drive scope. "
                  "Re-run setup_auth.py (with the updated scopes) and replace token.json.")

  return creds, None


def get_drive_service():
  """Get a Drive API service object, reusing the same OAuth token as Gmail/Calendar."""
  creds, error = _load_credentials()
  if error:
    return error
  try:
    return build('drive', 'v3', credentials=creds)
  except Exception as e:
    return f"Drive API error: {e}"


def get_docs_service():
  """Get a Google Docs API service object, reusing the same OAuth token as Gmail/Calendar."""
  creds, error = _load_credentials()
  if error:
    return error
  try:
    return build('docs', 'v1', credentials=creds)
  except Exception as e:
    return f"Docs API error: {e}"


def search_drive_files(query: str = '', max_results: int = 10) -> str:
  """Search or list files in the owner's Google Drive. Returns file IDs, names, and links."""
  service = get_drive_service()
  if isinstance(service, str):
    return service

  try:
    max_results = min(max(1, int(max_results)), 50)
  except (TypeError, ValueError):
    max_results = 10

  # Drive query language uses single quotes; escape any in the user's text.
  safe_query = (query or '').replace("'", "\\'")
  if safe_query:
    q = f"name contains '{safe_query}' and mimeType != 'application/vnd.google-apps.folder'"
  else:
    q = "mimeType != 'application/vnd.google-apps.folder'"

  try:
    files = []
    page_token = None
    while len(files) < max_results:
      result = service.files().list(
        q=q,
        spaces='drive',
        orderBy='modifiedTime desc',
        fields='nextPageToken, files(id, name, mimeType, modifiedTime, webViewLink)',
        pageSize=min(50, max_results - len(files)),
        pageToken=page_token).execute()
      files.extend(result.get('files', []))
      page_token = result.get('nextPageToken')
      if not page_token:
        break

    if not files:
      if safe_query:
        return f"No files found matching '{safe_query}'."
      return "No files found in your Drive."

    lines = [f"Drive files ({len(files)}):"]
    for file in files:
      modified = (file.get('modifiedTime') or '')[:16].replace('T', ' ')
      lines.append(f"  [{file['id']}] {file.get('name', '(no name)')} "
                   f"({file.get('mimeType', 'unknown')}, modified {modified})\n"
                   f"    {file.get('webViewLink', '')}")
    return '\n'.join(lines)
  except Exception as e:
    logging.error(f"Drive search error: {e}")
    return f"Drive API error: {e}"


def read_drive_file(file_id: str) -> str:
  """Read the content of a Drive file. Google Docs are exported to plain text; text files are downloaded."""
  if not file_id:
    return "Drive API error: file_id is required."

  service = get_drive_service()
  if isinstance(service, str):
    return service

  try:
    meta = service.files().get(fileId=file_id, fields='id, name, mimeType, modifiedTime, webViewLink').execute()
  except Exception as e:
    logging.error(f"Drive file lookup error: {e}")
    return f"Drive API error: {e}"

  mime = meta.get('mimeType', '')
  name = meta.get('name', '(no name)')

  try:
    if mime == GOOGLE_DOC_MIME:
      content = service.files().export(fileId=file_id, mimeType='text/plain').execute()
    elif mime in TEXT_MIMES or mime.startswith('text/'):
      content = service.files().get_media(fileId=file_id).execute().decode('utf-8', errors='replace')
    else:
      return (f"File '{name}' is a {mime}, which cannot be read as text.\n"
              f"Link: {meta.get('webViewLink', '(no link)')}")
  except Exception as e:
    logging.error(f"Drive file read error: {e}")
    return f"Drive API error: {e}"

  modified = (meta.get('modifiedTime') or '')[:16].replace('T', ' ')
  body = (content or '').strip()
  body = (body[:_READ_TRUNCATE] + '\n\n[Content truncated]') if len(body) > _READ_TRUNCATE else body
  return f"File: {name}\nModified: {modified}\n\n{body}"


def _get_default_folder_id() -> str:
  """Optional default Drive folder from config.yaml (owner.drive_folder_id)."""
  try:
    return config.load_config().get('owner', {}).get('drive_folder_id', '') or ''
  except Exception:
    return ''


def create_drive_doc(title: str, content: str = '', folder_id: str = None) -> str:
  """Create a new Google Doc in the owner's Drive. Returns a confirmation with the document URL."""
  if not title:
    return "Drive API error: title is required."

  folder_id = folder_id or _get_default_folder_id()

  service = get_docs_service()
  if isinstance(service, str):
    return service

  try:
    doc = service.documents().create(body={'title': title}).execute()
    doc_id = doc.get('documentId', '')
    if not doc_id:
      return "Drive API error: Document was created but no ID was returned."

    requests_list = []
    if folder_id:
      requests_list.append({'addParent': {'fileId': doc_id, 'parentId': folder_id}})
    if content:
      requests_list.append({'insertText': {'location': {'index': 1}, 'text': content}})
    if requests_list:
      service.documents().batchUpdate(documentId=doc_id, body={'requests': requests_list}).execute()

    url = doc.get('documentProperties', {}).get('url') or f"https://docs.google.com/document/d/{doc_id}/edit"
    location = f"in folder {folder_id}" if folder_id else "in My Drive"
    return f"Google Doc '{title}' created {location}. Link: {url}"
  except Exception as e:
    logging.error(f"Drive create doc error: {e}")
    return f"Drive API error: {e}"


def delete_drive_file(file_id: str) -> str:
  """Move a Drive file to the trash (recoverable).

  INTERNAL ONLY — never expose this as an LLM tool. Deletions must go through
  propose_drive_file_deletion, which requires explicit owner approval on Telegram.
  """
  if not file_id:
    return "Drive API error: file_id is required."

  service = get_drive_service()
  if isinstance(service, str):
    return service

  try:
    service.files().trash(fileId=file_id).execute()
    return f"File {file_id} has been moved to the Drive trash (recoverable from the trash bin)."
  except Exception as e:
    logging.error(f"Drive delete error: {e}")
    return f"Drive API error: {e}"


def _get_owner_chat_id() -> str:
  cfg = config.load_config().get('owner', {})
  return cfg.get('owner_chat_id', cfg.get('chat_id', ''))


def propose_drive_file_deletion(file_id: str) -> str:
  """Propose deleting a Drive file to the owner via Telegram.

  The file is NOT deleted here. A proposal row is stored in whatsapp.db, the
  owner gets a Telegram message with Approve/Reject buttons, and the file is
  only moved to the trash after explicit approval (handled in bot.py).
  """
  if not file_id:
    return "Drive API error: file_id is required."

  service = get_drive_service()
  if isinstance(service, str):
    return service

  # Confirm the file exists and gather details for the approval message
  try:
    meta = service.files().get(fileId=file_id, fields='id, name, mimeType, webViewLink').execute()
  except Exception as e:
    logging.error(f"Drive file lookup error: {e}")
    return f"Drive API error: Could not look up file {file_id}: {e}"

  try:
    owner_id = _get_owner_chat_id()
    if not owner_id or owner_id == "SET_ME":
      return "Error: Owner Chat ID not configured. Please set chat_id in the owner section of config.yaml."

    # Save proposal to DB (self-healing schema)
    proposal_id = str(uuid.uuid4())[:8]
    conn = sqlite3.connect(os.path.join(ROOT_DIR, 'whatsapp.db'), timeout=10.0)
    cursor = conn.cursor()
    cursor.execute("CREATE TABLE IF NOT EXISTS drive_deletion_proposals ("
                   "proposal_id TEXT PRIMARY KEY, "
                   "file_id TEXT, "
                   "file_name TEXT, "
                   "file_mime TEXT, "
                   "status TEXT DEFAULT 'pending', "
                   "created_at DATETIME DEFAULT CURRENT_TIMESTAMP)")
    cursor.execute(
      "INSERT INTO drive_deletion_proposals (proposal_id, file_id, file_name, file_mime, status) "
      "VALUES (?, ?, ?, ?, ?)", (proposal_id, file_id, meta.get('name', ''), meta.get('mimeType', ''), 'pending'))
    conn.commit()
    conn.close()

    # Send Telegram notification with approve/reject buttons
    with open(os.path.join(ROOT_DIR, 'token')) as f:
      bot_token = f.read().strip()

    text = (f"⚠️ <b>DRIVE DELETION PROPOSAL</b>\n\n"
            f"📄 <b>File</b>: {html.escape(meta.get('name', ''))}\n"
            f"🏷️ <b>Type</b>: {html.escape(meta.get('mimeType', 'unknown'))}\n"
            f"🔗 <b>Link</b>: {html.escape(meta.get('webViewLink', ''))}\n\n"
            "The file will be moved to the Drive trash (recoverable). "
            "It is only deleted if you press Approve.")

    keyboard = {
      "inline_keyboard": [[{
        "text": "Approve ✅",
        "callback_data": f"dapp_{proposal_id}"
      }, {
        "text": "Reject ❌",
        "callback_data": f"drej_{proposal_id}"
      }]]
    }

    resp = requests.post(
      f"https://api.telegram.org/bot{bot_token}/sendMessage",
      json={
        "chat_id": owner_id,
        "text": text,
        "parse_mode": "HTML",
        "reply_markup": json.dumps(keyboard)
      })
    logging.info(f"Telegram API Response for Drive Deletion Proposal {proposal_id}: {resp.status_code}")
    if resp.status_code == 200:
      return f"Deletion proposal sent to owner for approval (ID: {proposal_id})."
    return f"Error sending Telegram notification: {resp.text}"
  except Exception as e:
    logging.error(f"Drive deletion proposal error: {e}")
    return f"Error proposing deletion: {e}"
