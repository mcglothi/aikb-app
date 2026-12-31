"""Values that look like a password or key are taken out of a note before an assistant gets it."""
import time

import pytest

from aikb_app.hidden_values import MARK, hide

P, K = "Hunter2!x", "a8f3k2m9d0s8f7g6h5j4"


@pytest.mark.parametrize("text", [
    f"password: {P}", f"**Password:** {P}", f"| Password | {P} |", f"| user | password |\n|---|---|\n| admin | {P} |",
    f"Password\n{P}", f"**Password**\n\n`{P}`", f"- pw: {P}", f"- pass: {P}", "- pass: sunshine", f"user/pass: admin / {P}", f"login admin / {P}",
    f"creds: admin:{P}", f"export DB_PASSWORD={P}", f"db_password: {P}", f"root_password = '{P}'", f"adminPassword: {P}",
    f"api key `{K}`", f"API key: {K}", f"key: {K}", f"SONARR_API_KEY: {K}", f"token: {K}", f"secret: {K}", f"The wifi password is {P}",
    f"The pump login is pw: {P}", f"mysql -u root -p{P}", f"curl -u admin:{P} https://x", f"tool --api-key {K}", f"sshpass -p {P} ssh box", "PIN: 482913",
    f"plexToken: {K}", "a8f3k2m9d0s8f7g6h5j4e1b2c3d4f5a6", f"| Name | API key |\n|:--|--:|\n| Plex | `{K}` |\n| Other | {K} |",
    f"Service | Password\n---|---\nprod | {P}\nlab | {P}", f"{MARK} password: {P}", f"Admin password\n{P}",
])
def test_taken_out(text):
    shown, count = hide(text)
    assert count and MARK in shown and P not in shown and K not in shown and "sunshine" not in shown and "482913" not in shown and "e1b2c3" not in shown


def test_heading_names_the_line_below():
    assert hide(P, "Password") == (MARK, 1)


@pytest.mark.parametrize("text", [
    "The password is stored in Bitwarden.", "Passwords: see the vault", "password: $DB_PASSWORD", "token: ${TOKEN}", "api key: <your key>",
    "Tokens are counted per request.", "Key points: three things", "The key is to water them early.", "Primary key: id", "key: value",
    "commit 1234567890abcdef1234567890abcdef12345678", "id 123e4567-e89b-12d3-a456-426614174000", "Keyboard: Keychron K2",
    "| Key | Meaning |\n|---|---|\n| Enter | Opens it |", "Login page / Settings", "https://example.org/a/very/long/path-1234567890-abcdefghijkl",
    "Password rotation: every 90 days", "The next meeting is on Tuesday.", "Token limit: 25,000", "docker run -p 8080:80 -u 1000:1000 web",
    "Secret Santa: 24 December", MARK, f"password: {MARK}", f"| Password | {MARK} |", "the-quick-brown-fox-jumps-over-the-lazy-dog-2", "",
])
def test_left_alone(text):
    assert hide(text) == (text, 0)


def test_only_the_value_goes():
    assert hide(f"Router\nuser: admin\npassword: {P}\nIt is in the hall.") == (f"Router\nuser: admin\npassword: {MARK}\nIt is in the hall.", 1)


def test_long_text_takes_no_time():
    for text in ("a" * 400_000, "password " * 40_000, "a:" * 200_000, "|a" * 200_000, "-u a:" * 80_000, "login " * 60_000, "a1-" * 130_000, "mysql " * 60_000):
        start = time.perf_counter()
        hide(text)
        assert time.perf_counter() - start < 5, text[:10]
