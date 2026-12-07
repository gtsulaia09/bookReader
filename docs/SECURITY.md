# Security model

BookReader is a single-user local app. The threats that matter: a malicious **website** being imported, a malicious **web page in your browser** talking to the local server, and **credentials** (Google, site sign-ins) leaking.

## Local server

- Listens on `127.0.0.1` only.
- **Host check:** requests whose `Host` header isn't `127.0.0.1` or `localhost` are rejected. This blocks DNS-rebinding attacks from web pages.
- **CSRF:** every state-changing request must carry the custom header `X-BookReader: 1`. Browsers can't add custom headers to cross-site requests without a CORS preflight, and the server sends no CORS headers.
- The UI is served with a strict Content-Security-Policy: no inline scripts, no third-party origins.
- Book text and translations are rendered as text nodes, never as HTML.

## Website import (untrusted input)

- **SSRF protection** (`web/safety.py`): every URL, and every redirect hop (redirects are followed manually), is resolved and refused if any address is:
  - loopback, private (RFC 1918), link-local, CGNAT, multicast or reserved
  - IPv6-mapped private
  - unspecified, or on a sensitive port
  - Non-http(s) schemes and URLs with embedded credentials are refused too.
- The headless browser routes every request through the same check, including sub-resources, so a page cannot make Chromium reach your router or the local server.
- **Residual risk:** DNS can change between the check and the connection (TOCTOU rebinding). The window is small, and the local server additionally requires the Host header and the CSRF header.
- **Limits and hygiene:**
  - timeouts, response size limits and a per-host request interval
  - a page budget per book; only same-site, book-related links are followed
  - `robots.txt` respected
  - extracted content is converted to plain text blocks, so no site HTML, scripts or styles ever reach the UI
- **No evasion:** 401/402/403/407/429/451 responses and CAPTCHA pages stop the import with an explanation. There is no retry with spoofed headers, and no CAPTCHA solving.

## Credentials

- **Google:** OAuth installed-app flow in your own browser; the app never sees your password.
  - Refresh and access tokens are stored in the **macOS Keychain** (`keyring`, service "BookReader YouTube").
  - The OAuth client JSON is stored in the data folder with mode 0600 and never logged.
  - **Disconnect** revokes the token at Google and deletes it locally.
- **Website sign-ins:** done by you in a visible, controlled browser window. Only the resulting cookie storage is saved (0600, per site), and it can be deleted from the import screen. Passwords are never stored.
- No secrets are hard-coded. API keys are not used.

## Data

- Everything stays on the machine: `~/Library/Application Support/BookReader`, or `--data`.
- Nothing is sent anywhere except:
  - requests to the websites you import
  - Ollama on localhost
  - YouTube uploads you start or enable
- There is no telemetry. Hugging Face downloads (optional Piper voices) fetch public model files only.
