import os

from google_auth_oauthlib.flow import InstalledAppFlow

# Keep this list in sync with SCOPES in tools/google_auth.py (used by the
# server-side re-auth flow in tools/google_calendar.py).
# If modifying these scopes, delete the file token.json.
SCOPES = [
  'https://www.googleapis.com/auth/calendar.readonly', 'https://www.googleapis.com/auth/calendar.events',
  'https://www.googleapis.com/auth/gmail.modify', 'https://www.googleapis.com/auth/drive',
  'https://www.googleapis.com/auth/documents'
]


def main():
  print("--- Google APIs Local Auth Setup (Calendar, Gmail, Drive) ---")

  if not os.path.exists('credentials.json'):
    print("Error: credentials.json not found in the current directory.")
    print("Please ensure you have downloaded the OAuth 2.0 Client ID JSON from Google Cloud Console.")
    return

  flow = InstalledAppFlow.from_client_secrets_file('credentials.json', SCOPES)

  # This will open your local browser for authentication
  creds = flow.run_local_server(port=0)

  # Save the credentials to token.json
  with open('token.json', 'w') as token:
    token.write(creds.to_json())

  print("\n✅ Success! 'token.json' has been created.")
  ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
  print(f"Now, upload 'token.json' to your server in {ROOT_DIR}/")


if __name__ == '__main__':
  main()
