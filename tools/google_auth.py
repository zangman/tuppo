"""Shared Google OAuth scopes for Tuppo's Google API integrations.

Single source of truth for the scopes requested by:
  - setup_auth.py (local browser auth flow)
  - tools/google_calendar.py (server-side re-auth fallback)

If you change these scopes, delete token.json and re-run setup_auth.py.
"""

# Full 'drive' scope is required so deletions work on the owner's existing files.
# Destructive operations (delete) are only ever performed through the
# human-in-the-loop Telegram approval flow (see propose_drive_file_deletion
# in tools/google_drive.py). Never add a tool that calls delete_drive_file
# directly.
SCOPES = [
  'https://www.googleapis.com/auth/calendar.readonly', 'https://www.googleapis.com/auth/calendar.events',
  'https://www.googleapis.com/auth/gmail.modify', 'https://www.googleapis.com/auth/drive',
  'https://www.googleapis.com/auth/documents'
]
