"""Settings → Connections: API keys and accounts Hirondesk can use."""

from __future__ import annotations

import streamlit as st

from application_autopilot.agent_access import claude_code_path, open_claude_login_terminal
from application_autopilot.ai_provider import claude_subscription_status, is_local_ai_endpoint, load_ai_settings, provider_status, save_ai_settings
from application_autopilot.connections import CredentialStoreError, forget_provider_api_key, provider_api_key, provider_key_source, save_provider_api_key, secure_store_status
from application_autopilot.db import database_path
from application_autopilot.web_common import _load_local_settings, _page_hero, _save_local_settings


def _connections_tab() -> None:
    _page_hero(
        "Choose what connects · AI and optional services",
        "Connections",
        "Everything works on this computer without an account. Choose an AI provider only when you want an AI-assisted action.",
    )
    flash_message = st.session_state.pop("connections_flash_message", "")
    if flash_message:
        st.success(str(flash_message))
    st.info("Local job tracking, saved answers, and manual document preparation do not require accounts. The built-in CV importer accepts a Reactive Resume JSON export only, so an account may be needed to create that file. Apply now requires a Reactive Resume account, a read-only API key, and a Full access tracking key; Full access permits deletion in Reactive Resume, though Hirondesk does not use it to delete. Without those keys, the built-in Apply now runner is unavailable.")
    settings = _load_local_settings()

    ai_settings = load_ai_settings()
    provider_choices = {
        "AI off · manual workflows only": "manual",
        "OpenAI-compatible API or local model": "openai_compatible",
        "Claude Code account": "claude_code",
    }
    reverse_provider_choices = {value: key for key, value in provider_choices.items()}
    current_ai_provider = ai_settings["provider"]
    current_choice = reverse_provider_choices.get(current_ai_provider, next(iter(provider_choices)))
    with st.container(border=True):
        st.markdown("### AI provider")
        st.caption("If Claude Code is installed on this computer, Hirondesk uses it until you choose something else; otherwise AI starts off. Each AI task starts only when you choose it. Claude Code sends prompts to an AI service for processing; a remote OpenAI-compatible endpoint receives the selected prompt and text. Requests may include candidate facts, answers, or job text, and are not sent to Hirondesk servers.")
        with st.form("ai_provider_settings_form"):
            provider_choice = st.selectbox("Use AI", list(provider_choices), index=list(provider_choices).index(current_choice))
            selected_provider = provider_choices[provider_choice]
            provider_name = st.text_input(
                "Provider label",
                value=ai_settings.get("provider_name", "OpenAI-compatible service"),
                disabled=selected_provider != "openai_compatible",
            )
            base_url = st.text_input(
                "API base URL",
                value=ai_settings.get("base_url", "https://api.openai.com/v1"),
                disabled=selected_provider != "openai_compatible",
                help="Remote services require HTTPS. HTTP is accepted only for localhost/127.0.0.1/::1, such as a local Ollama or LM Studio server.",
            )
            model_name = st.text_input(
                "Model name",
                value=ai_settings.get("model", ""),
                disabled=selected_provider != "openai_compatible",
                help="Use a model name accepted by the selected endpoint.",
            )
            api_key = st.text_input(
                "API key (leave blank to keep the saved key)",
                type="password",
                value="",
                disabled=selected_provider != "openai_compatible",
            )
            vault_available, vault_reason = secure_store_status()
            storage_choices = {"OS credential vault": "keychain", "Local restricted-permission file (not encrypted)": "local_file"}
            default_storage = "keychain" if vault_available else "local_file"
            storage_choice = st.selectbox(
                "Where to store this API key",
                list(storage_choices),
                index=list(storage_choices.values()).index(default_storage),
                disabled=selected_provider != "openai_compatible",
            )
            save_ai = st.form_submit_button("Save AI settings", type="primary")
        if selected_provider == "openai_compatible":
            if provider_api_key("openai_compatible"):
                st.caption("An API key is saved locally in " + provider_key_source("openai_compatible") + ". The key is never displayed.")
            if not vault_available:
                st.caption(f"OS credential-vault status: {vault_reason}. You can still use the local restricted-permission file; it is not encrypted.")
            if is_local_ai_endpoint(base_url):
                st.caption("This is a local endpoint. Hirondesk will not add an API key unless you enter one.")
        if save_ai:
            try:
                save_ai_settings(selected_provider, provider_name=provider_name, base_url=base_url, model=model_name)
                if selected_provider == "openai_compatible" and api_key.strip():
                    save_provider_api_key("openai_compatible", api_key, storage=storage_choices[storage_choice])
                st.session_state["connections_flash_message"] = "AI settings saved on this computer. Hirondesk did not test the provider or send a prompt."
                st.rerun()
            except (ValueError, CredentialStoreError) as exc:
                st.error(str(exc))
        ready, status_message = provider_status(selected_provider)
        if selected_provider == "manual":
            st.info(status_message)
        elif ready:
            st.success(status_message)
        else:
            st.warning(status_message)
        if selected_provider == "openai_compatible":
            st.caption("Supported format: OpenAI-compatible Chat Completions. This includes OpenAI API and compatible gateways or local servers such as Ollama/LM Studio. A remote endpoint receives each prompt and may charge its own usage fees. A localhost endpoint needs no account or key; confirm its service is not forwarding requests elsewhere.")
            if st.button("Forget saved API key", key="forget_custom_ai_key", disabled=not provider_api_key("openai_compatible")):
                try:
                    forget_provider_api_key("openai_compatible")
                    st.success("Saved AI key removed from available local stores.")
                    st.rerun()
                except CredentialStoreError as exc:
                    st.error(str(exc))

    st.markdown("### Accounts you may choose to use")
    st.markdown(
        "- **Claude Code account:** only if Claude Code is your selected provider or you use its interactive drafting tools.\n"
        "- **AI API account and key:** only for a remote OpenAI-compatible provider. A local Ollama/LM Studio endpoint needs no account.\n"
        "- **Reactive Resume:** the CV importer accepts a Reactive Resume JSON export only, so an account may be needed to create that file. Built-in Apply now needs a read-only key and a Full access tracking key; the latter also permits deletion in Reactive Resume. Without those keys, local search and document preparation remain available, but Hirondesk's Apply now runner cannot start.\n"
        "- **LinkedIn:** only if you choose to download your own Experience/Skills archive; Hirondesk never signs in or fetches your profile.\n"
        "- **GitHub:** only if you choose to share a reviewed, question-only contribution with the community. Employer-site sign-ins are handled by you in the visible browser."
    )

    with st.container(border=True):
        st.markdown("### Claude Code account")
        st.write("When Claude Code is selected, structured AI tasks use a one-shot CLI request with tools disabled and session saving off. For tailored documents, Hirondesk can open the selected job’s private workspace in an interactive Terminal window, where Claude Code keeps its normal permission prompts. This optional setup is not required for other AI providers.")
        claude_account = settings.get("claude_code_account") if isinstance(settings.get("claude_code_account"), dict) else {}
        with st.form("claude_code_account_metadata"):
            claude_label = st.text_input(
                "Claude account label (optional)",
                value=str(claude_account.get("display_name") or ""),
                placeholder="e.g. Personal Claude subscription",
                key="claude_code_account_label",
            )
            claude_email = st.text_input(
                "Claude account email (optional)",
                value=str(claude_account.get("account_email") or ""),
                placeholder="name@example.com",
                key="claude_code_account_email",
            )
            save_claude_metadata = st.form_submit_button("Save Claude account label")
        if save_claude_metadata:
            settings["claude_code_account"] = {
                "display_name": claude_label.strip()[:120],
                "account_email": claude_email.strip()[:254],
            }
            _save_local_settings(settings)
            st.session_state["connections_flash_message"] = "Claude account label saved privately. This information does not sign in to Claude Code."
            st.rerun()
        executable = claude_code_path()
        if executable:
            # One status slot above the button: Refresh updates it instead of adding a second message.
            status_slot = st.container()
            refresh_status = st.button("Refresh Claude Code sign-in status", key="connections_refresh_claude_status")
            if selected_provider == "claude_code" or refresh_status:
                ready, status_message = claude_subscription_status(force=refresh_status)
                if ready:
                    status_slot.success(status_message)
                else:
                    status_slot.warning(status_message)
            else:
                status_slot.caption("Claude Code sign-in was not checked because another provider is selected. Claude Code is only needed for its optional interactive workspace and background draft-generation queue.")
            if st.button("Open Claude Code sign-in in Terminal", key="connections_open_claude_login", width="stretch"):
                try:
                    open_claude_login_terminal(database_path().parent)
                    st.success("Terminal opened. Complete sign-in in Claude Code; Hirondesk will not see or store the sign-in details.")
                except RuntimeError as exc:
                    st.error(str(exc))
        else:
            if selected_provider == "claude_code":
                st.warning("Claude Code CLI is not installed or is not on the dashboard’s PATH.")
            else:
                st.caption("Claude Code is not installed; it is optional unless you want its interactive workspace or background draft-generation queue.")
            st.link_button("Open Claude Code installation guide", "https://code.claude.com/docs/en/quickstart", width="stretch")
            st.caption("After installation, restart the dashboard and use the sign-in button. Claude Code account sign-in is separate from any API key.")
        st.caption("For tailored documents, choose a job in Application desk, create and review its brief, then explicitly allow Claude Code to open that one workspace.")

    with st.container(border=True):
        st.markdown("### What your selected AI provider does")
        st.markdown(
        "1. **Structured AI tasks:** job extraction, answer translation, drafting, and review use the provider selected above. Claude Code runs through its local CLI; an OpenAI-compatible service receives a direct request from Hirondesk; a localhost model endpoint can process the request on this computer.\n"
        "2. **Manual AI work:** create a job brief locally, then download it and upload it to any AI service or local model you choose. This upload happens outside Hirondesk; the brief can contain candidate facts, the posting, and approved answers.\n"
        "3. **AI off:** local profile, search, answer-library, and document review tools remain available, and you can prepare files manually. The interactive isolated job workspace and background multi-role draft generation queue currently require Claude Code."
        )
