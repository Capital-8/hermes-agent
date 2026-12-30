"""Stdio MCP servers get the CA settings they need behind TLS inspection, and no proxy password or bypass list."""

from __future__ import annotations

import pytest

from tools.mcp.transport import _build_safe_env, _interpolate_env_vars


def test_stdio_server_gets_ca_settings_but_proxies_only_when_its_env_names_them(
        tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    full, private = tmp_path / "full.pem", tmp_path / "private.pem"
    full.write_text("-----BEGIN CERTIFICATE-----\n" * 140, encoding="utf-8")
    private.write_text("-----BEGIN CERTIFICATE-----\n", encoding="utf-8")
    parent = {"NODE_EXTRA_CA_CERTS": str(private), "REQUESTS_CA_BUNDLE": str(full), "SSL_CERT_FILE": str(private),
              "HTTPS_PROXY": "http://user:pw@proxy.corp:3128", "NO_PROXY": "git.corp"}
    for key in (*parent, "CURL_CA_BUNDLE", "https_proxy", "no_proxy"):
        monkeypatch.delenv(key, raising=False)
    for key, value in parent.items():
        monkeypatch.setenv(key, value)

    env = _build_safe_env(None)
    assert {key: env.get(key) for key in parent} == {
        "NODE_EXTRA_CA_CERTS": str(private), "REQUESTS_CA_BUNDLE": str(full),
        "SSL_CERT_FILE": None,  # one private CA would replace the public roots the server trusts today
        "HTTPS_PROXY": None, "NO_PROXY": None}

    named = _build_safe_env(_interpolate_env_vars({key: f"${{{key}}}" for key in parent}))
    assert {key: named.get(key) for key in parent} == parent
