"""Tests for tools/google_drive.py with mocked Drive/Docs API services."""

import os
import sqlite3
import types
from unittest.mock import MagicMock

import google_drive


def _drive_service(files=None, meta=None, export_text=None, media_bytes=None):
  """Build a fake Drive service with canned API responses."""
  service = MagicMock(name="drive_service")
  service.files.return_value.list.return_value.execute.return_value = {
    "files": files or [],
    "nextPageToken": None,
  }
  if meta is not None:
    service.files.return_value.get.return_value.execute.return_value = meta
  if export_text is not None:
    service.files.return_value.export.return_value.execute.return_value = export_text
  if media_bytes is not None:
    service.files.return_value.get_media.return_value.execute.return_value = media_bytes
  return service


def _docs_service(doc=None):
  """Build a fake Docs API service with canned API responses."""
  service = MagicMock(name="docs_service")
  service.documents.return_value.create.return_value.execute.return_value = doc or {
    "documentId": "doc123",
    "documentProperties": {
      "url": "https://docs.google.com/document/d/doc123/edit"
    },
  }
  return service


def _fake_config(monkeypatch, owner=None):
  """Patch google_drive's config module with a controlled owner dict."""
  fake_config = types.ModuleType("util.config")
  fake_config.load_config = lambda: {"owner": owner or {}}
  monkeypatch.setattr(google_drive, "config", fake_config)


def _patch_root_and_telegram(monkeypatch, tmp_path, owner_chat_id="12345"):
  """Point google_drive at a temp ROOT_DIR with a fake bot token, and stub requests.post."""
  (tmp_path / "token").write_text("fake-bot-token")
  monkeypatch.setattr(google_drive, "ROOT_DIR", str(tmp_path))
  _fake_config(monkeypatch, owner={"chat_id": owner_chat_id})
  fake_requests = types.ModuleType("requests")
  fake_response = MagicMock(name="response")
  fake_response.status_code = 200
  fake_response.text = "OK"
  fake_requests.post = MagicMock(return_value=fake_response)
  monkeypatch.setattr(google_drive, "requests", fake_requests)
  return fake_requests


# ---------------------------------------------------------------------------
# search_drive_files
# ---------------------------------------------------------------------------


def test_search_drive_files_formats_results(monkeypatch):
  files = [{
    "id": "file1",
    "name": "Budget 2026.docx",
    "mimeType": "application/vnd.google-apps.document",
    "modifiedTime": "2026-05-20T10:30:00.000Z",
    "webViewLink": "https://drive.google.com/file/d/file1/view",
  }]
  monkeypatch.setattr(google_drive, "get_drive_service", lambda: _drive_service(files=files))

  result = google_drive.search_drive_files(query="Budget")

  assert "Drive files (1):" in result
  assert "[file1] Budget 2026.docx" in result
  assert "modified 2026-05-20 10:30" in result
  assert "https://drive.google.com/file/d/file1/view" in result


def test_search_drive_files_empty(monkeypatch):
  monkeypatch.setattr(google_drive, "get_drive_service", lambda: _drive_service(files=[]))

  assert "No files found" in google_drive.search_drive_files()
  assert "No files found" in google_drive.search_drive_files(query="anything")


def test_search_drive_files_escapes_quotes_in_query(monkeypatch):
  service = _drive_service(files=[])
  monkeypatch.setattr(google_drive, "get_drive_service", lambda: service)

  google_drive.search_drive_files(query="O'Brien notes")

  call_kwargs = service.files.return_value.list.call_args.kwargs
  assert "O\\'Brien notes" in call_kwargs["q"]
  assert "mimeType != 'application/vnd.google-apps.folder'" in call_kwargs["q"]


def test_search_drive_files_passthrough_error_string(monkeypatch):
  monkeypatch.setattr(google_drive, "get_drive_service", lambda: "Drive API error: No valid credentials.")

  assert google_drive.search_drive_files() == "Drive API error: No valid credentials."


def test_search_drive_files_api_exception(monkeypatch):
  service = _drive_service(files=[])
  service.files.return_value.list.return_value.execute.side_effect = RuntimeError("boom")
  monkeypatch.setattr(google_drive, "get_drive_service", lambda: service)

  assert "Drive API error" in google_drive.search_drive_files()


# ---------------------------------------------------------------------------
# read_drive_file
# ---------------------------------------------------------------------------


def test_read_drive_file_google_doc(monkeypatch):
  meta = {
    "id": "docfile1",
    "name": "Meeting Notes.docx",
    "mimeType": "application/vnd.google-apps.document",
    "modifiedTime": "2026-05-20T10:30:00.000Z",
    "webViewLink": "https://drive.google.com/file/d/docfile1/view",
  }
  service = _drive_service(meta=meta, export_text="hello world")
  monkeypatch.setattr(google_drive, "get_drive_service", lambda: service)

  result = google_drive.read_drive_file("docfile1")

  assert "File: Meeting Notes.docx" in result
  assert "hello world" in result
  service.files.return_value.export.assert_called_once_with(fileId="docfile1", mimeType="text/plain")


def test_read_drive_file_text_file(monkeypatch):
  meta = {
    "id": "textfile1",
    "name": "notes.txt",
    "mimeType": "text/plain",
    "modifiedTime": "2026-05-20T10:30:00.000Z",
    "webViewLink": "https://drive.google.com/file/d/textfile1/view",
  }
  service = _drive_service(meta=meta, media_bytes=b"line1\nline2")
  monkeypatch.setattr(google_drive, "get_drive_service", lambda: service)

  result = google_drive.read_drive_file("textfile1")

  assert "File: notes.txt" in result
  assert "line1" in result
  assert "line2" in result


def test_read_drive_file_binary_rejected(monkeypatch):
  meta = {
    "id": "pdffile1",
    "name": "invoice.pdf",
    "mimeType": "application/pdf",
    "modifiedTime": "2026-05-20T10:30:00.000Z",
    "webViewLink": "https://drive.google.com/file/d/pdffile1/view",
  }
  monkeypatch.setattr(google_drive, "get_drive_service", lambda: _drive_service(meta=meta))

  result = google_drive.read_drive_file("pdffile1")

  assert "cannot be read as text" in result
  assert "https://drive.google.com/file/d/pdffile1/view" in result


def test_read_drive_file_truncates_long_content(monkeypatch):
  meta = {
    "id": "docfile2",
    "name": "Long Doc.docx",
    "mimeType": "application/vnd.google-apps.document",
    "modifiedTime": "2026-05-20T10:30:00.000Z",
    "webViewLink": "https://drive.google.com/file/d/docfile2/view",
  }
  monkeypatch.setattr(google_drive, "get_drive_service", lambda: _drive_service(meta=meta, export_text="x" * 5000))

  result = google_drive.read_drive_file("docfile2")

  assert "[Content truncated]" in result
  assert len(result) < 4300


def test_read_drive_file_requires_id():
  assert "file_id is required" in google_drive.read_drive_file("")


def test_read_drive_file_passthrough_error_string(monkeypatch):
  monkeypatch.setattr(google_drive, "get_drive_service", lambda: "Drive API error: boom")

  assert google_drive.read_drive_file("any") == "Drive API error: boom"


# ---------------------------------------------------------------------------
# create_drive_doc
# ---------------------------------------------------------------------------


def test_create_drive_doc_with_content(monkeypatch):
  _fake_config(monkeypatch)
  service = _docs_service()
  monkeypatch.setattr(google_drive, "get_docs_service", lambda: service)

  result = google_drive.create_drive_doc("Weekly Report", "content here")

  assert "Weekly Report" in result
  assert "in My Drive" in result
  assert "https://docs.google.com/document/d/doc123/edit" in result
  batch_body = service.documents.return_value.batchUpdate.call_args.kwargs["body"]
  assert {"insertText": {"location": {"index": 1}, "text": "content here"}} in batch_body["requests"]


def test_create_drive_doc_no_content_skips_batch_update(monkeypatch):
  _fake_config(monkeypatch)
  service = _docs_service()
  monkeypatch.setattr(google_drive, "get_docs_service", lambda: service)

  result = google_drive.create_drive_doc("Empty Doc")

  assert "in My Drive" in result
  service.documents.return_value.batchUpdate.assert_not_called()


def test_create_drive_doc_explicit_folder(monkeypatch):
  _fake_config(monkeypatch)
  service = _docs_service()
  monkeypatch.setattr(google_drive, "get_docs_service", lambda: service)

  result = google_drive.create_drive_doc("T", "c", folder_id="folder42")

  assert "in folder folder42" in result
  batch_body = service.documents.return_value.batchUpdate.call_args.kwargs["body"]
  assert {"addParent": {"fileId": "doc123", "parentId": "folder42"}} in batch_body["requests"]


def test_create_drive_doc_default_folder_from_config(monkeypatch):
  _fake_config(monkeypatch, owner={"drive_folder_id": "cfgfolder99"})
  service = _docs_service()
  monkeypatch.setattr(google_drive, "get_docs_service", lambda: service)

  result = google_drive.create_drive_doc("T")

  assert "in folder cfgfolder99" in result
  batch_body = service.documents.return_value.batchUpdate.call_args.kwargs["body"]
  assert {"addParent": {"fileId": "doc123", "parentId": "cfgfolder99"}} in batch_body["requests"]


def test_create_drive_doc_requires_title(monkeypatch):
  _fake_config(monkeypatch)

  assert "title is required" in google_drive.create_drive_doc("")


def test_create_drive_doc_passthrough_error_string(monkeypatch):
  _fake_config(monkeypatch)
  monkeypatch.setattr(google_drive, "get_docs_service", lambda: "Docs API error: boom")

  assert google_drive.create_drive_doc("T") == "Docs API error: boom"


# ---------------------------------------------------------------------------
# delete_drive_file / propose_drive_file_deletion
# ---------------------------------------------------------------------------


def test_delete_drive_file_trashes(monkeypatch):
  service = _drive_service()
  monkeypatch.setattr(google_drive, "get_drive_service", lambda: service)

  result = google_drive.delete_drive_file("f1")

  assert "trash" in result
  service.files.return_value.trash.assert_called_once_with(fileId="f1")


def test_delete_drive_file_requires_id():
  assert "file_id is required" in google_drive.delete_drive_file("")


def test_propose_drive_file_deletion_sends_approval_request(monkeypatch, tmp_path):
  meta = {
    "id": "f1",
    "name": "old-contract.pdf",
    "mimeType": "application/pdf",
    "webViewLink": "https://drive.google.com/file/d/f1/view",
  }
  service = _drive_service(meta=meta)
  monkeypatch.setattr(google_drive, "get_drive_service", lambda: service)
  fake_requests = _patch_root_and_telegram(monkeypatch, tmp_path)

  result = google_drive.propose_drive_file_deletion("f1")

  assert "sent to owner for approval" in result
  # No file should be touched by the propose call itself
  service.files.return_value.trash.assert_not_called()
  # Proposal row persisted in the whatsapp.db inside the temp ROOT_DIR
  conn = sqlite3.connect(os.path.join(str(tmp_path), "whatsapp.db"))
  row = conn.execute("SELECT proposal_id, file_id, file_name, file_mime, status "
                     "FROM drive_deletion_proposals").fetchone()
  conn.close()
  assert row is not None
  assert row[1] == "f1"
  assert row[2] == "old-contract.pdf"
  assert row[3] == "application/pdf"
  assert row[4] == "pending"
  # Telegram payload carries approve/reject buttons for this proposal
  payload = fake_requests.post.call_args.kwargs["json"]
  assert f"dapp_{row[0]}" in payload["reply_markup"]
  assert f"drej_{row[0]}" in payload["reply_markup"]
  assert "old-contract.pdf" in payload["text"]


def test_propose_drive_file_deletion_file_not_found(monkeypatch, tmp_path):
  service = _drive_service()
  service.files.return_value.get.side_effect = RuntimeError("not found")
  monkeypatch.setattr(google_drive, "get_drive_service", lambda: service)
  _patch_root_and_telegram(monkeypatch, tmp_path)

  assert "Could not look up file" in google_drive.propose_drive_file_deletion("f1")


def test_propose_drive_file_deletion_requires_file_id():
  assert "file_id is required" in google_drive.propose_drive_file_deletion("")


def test_propose_drive_file_deletion_no_owner(monkeypatch, tmp_path):
  meta = {"id": "f1", "name": "x.pdf", "mimeType": "application/pdf", "webViewLink": ""}
  service = _drive_service(meta=meta)
  monkeypatch.setattr(google_drive, "get_drive_service", lambda: service)
  _patch_root_and_telegram(monkeypatch, tmp_path, owner_chat_id="")

  result = google_drive.propose_drive_file_deletion("f1")

  assert "Owner Chat ID not configured" in result
