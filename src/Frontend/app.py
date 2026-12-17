"""Streamlit UI for the authenticated, FastAPI-backed Sidekick."""

import os

import httpx
import streamlit as st


API_URL = os.getenv("SIDEKICK_API_URL", "http://127.0.0.1:8000").rstrip("/")
TIMEOUT = 300.0

st.set_page_config(page_title="Sidekick", page_icon="S", layout="wide")
st.title("Sidekick")
st.caption("Your personal co-worker")


def api_request(method: str, path: str, **kwargs) -> httpx.Response:
    headers = kwargs.pop("headers", {})
    token = st.session_state.get("access_token")
    if token:
        headers = {**headers, "Authorization": f"Bearer {token}"}
    return httpx.request(
        method,
        f"{API_URL}{path}",
        timeout=TIMEOUT,
        headers=headers,
        **kwargs,
    )


for key in ("access_token", "user", "history", "todos", "paused", "session_id", "sessions"):
    if key not in st.session_state:
        st.session_state[key] = [] if key in {"todos", "sessions", "history"} else None
if "paused" not in st.session_state:
    st.session_state.paused = False


def logout():
    for key in ("access_token", "user", "session_id", "history", "todos", "sessions"):
        st.session_state[key] = [] if key in {"history", "todos", "sessions"} else None
    st.session_state.paused = False


def load_sessions():
    response = api_request("GET", "/sessions")
    if response.status_code == 401:
        logout()
        st.rerun()
    response.raise_for_status()
    st.session_state.sessions = response.json()


if not st.session_state.access_token:
    tab_signup, tab_login = st.tabs(["Sign up", "Log in"])
    with tab_signup:
        with st.form("signup"):
            name = st.text_input("Name")
            email = st.text_input("Email")
            password = st.text_input("Password", type="password")
            submitted = st.form_submit_button("Create account", type="primary")
        if submitted:
            try:
                response = api_request(
                    "POST",
                    "/auth/signup",
                    json={"name": name, "email": email, "password": password},
                )
                response.raise_for_status()
                st.session_state.access_token = response.json()["access_token"]
                me = api_request("GET", "/auth/me")
                me.raise_for_status()
                st.session_state.user = me.json()
                st.rerun()
            except httpx.HTTPStatusError as error:
                st.error(error.response.json().get("detail", "Sign up failed"))
            except httpx.HTTPError as error:
                st.error(f"Sign up failed: {error}")

    with tab_login:
        with st.form("login"):
            email = st.text_input("Email")
            password = st.text_input("Password", type="password")
            submitted = st.form_submit_button("Log in", type="primary")
        if submitted:
            try:
                response = api_request(
                    "POST",
                    "/auth/login",
                    json={"email": email, "password": password},
                )
                response.raise_for_status()
                st.session_state.access_token = response.json()["access_token"]
                me = api_request("GET", "/auth/me")
                me.raise_for_status()
                st.session_state.user = me.json()
                st.rerun()
            except httpx.HTTPStatusError as error:
                st.error(error.response.json().get("detail", "Login failed"))
            except httpx.HTTPError as error:
                st.error(f"Login failed: {error}")
    st.stop()

if st.session_state.user is None:
    try:
        me = api_request("GET", "/auth/me")
        me.raise_for_status()
        st.session_state.user = me.json()
    except httpx.HTTPError:
        logout()
        st.rerun()

try:
    load_sessions()
except httpx.HTTPError as error:
    st.error(f"Could not load sessions: {error}")

with st.sidebar:
    st.write(f"Signed in as **{st.session_state.user['name']}**")
    if st.button("Log out", use_container_width=True):
        logout()
        st.rerun()

    st.subheader("Sessions")
    if st.button("New session", type="primary", use_container_width=True):
        response = api_request("POST", "/sessions", json={"title": "New conversation"})
        response.raise_for_status()
        result = response.json()
        st.session_state.session_id = result["session_id"]
        st.session_state.history = result["history"]
        st.session_state.todos = result["todos"]
        st.session_state.paused = result["paused"]
        load_sessions()
        st.rerun()

    for session in st.session_state.sessions:
        columns = st.columns([4, 1])
        if columns[0].button(
            session["title"][:40],
            key=f"open-{session['id']}",
            use_container_width=True,
        ):
            response = api_request("POST", f"/sessions/{session['id']}/open")
            response.raise_for_status()
            result = response.json()
            st.session_state.session_id = result["session_id"]
            st.session_state.history = result["history"]
            st.session_state.todos = result["todos"]
            st.session_state.paused = result["paused"]
            st.rerun()
        if columns[1].button("X", key=f"delete-{session['id']}", help="Delete session"):
            response = api_request("DELETE", f"/sessions/{session['id']}")
            response.raise_for_status()
            if st.session_state.session_id == session["id"]:
                st.session_state.session_id = None
                st.session_state.history = []
                st.session_state.todos = []
                st.session_state.paused = False
            load_sessions()
            st.rerun()

    st.subheader("Plan")
    if st.session_state.todos:
        for todo in st.session_state.todos:
            status = todo.get("status", "pending")
            content = todo.get("content", "")
            st.write(f"{'Done' if status == 'completed' else 'Pending'}: {content}")
    else:
        st.caption("The Sidekick will write its plan here as it works")

if not st.session_state.session_id:
    st.info("Create or open a session to begin.")
    st.stop()

session_id = st.session_state.session_id

if st.session_state.paused:
    if st.button("Approve and continue", type="primary"):
        response = api_request("POST", f"/sessions/{session_id}/resume")
        response.raise_for_status()
        result = response.json()
        st.session_state.history = result["history"]
        st.session_state.todos = result["todos"]
        st.session_state.paused = result["paused"]
        st.rerun()

controls = st.columns([1, 5])
if controls[0].button("Reset conversation"):
    response = api_request("POST", f"/sessions/{session_id}/reset")
    response.raise_for_status()
    result = response.json()
    st.session_state.history = result["history"]
    st.session_state.todos = result["todos"]
    st.session_state.paused = result["paused"]
    st.rerun()

for message in st.session_state.history:
    role = message["role"]
    with st.chat_message("assistant" if role == "assistant" else "user"):
        st.markdown(message["content"])

with st.form("sidekick_request", clear_on_submit=True):
    message = st.text_area("Your request", placeholder="What would you like Sidekick to do?")
    success_criteria = st.text_area(
        "Success criteria",
        placeholder="How should Sidekick determine that the task is complete?",
    )
    submitted = st.form_submit_button("Go!", type="primary")

if submitted:
    if not message.strip():
        st.warning("Enter a request.")
    else:
        with st.spinner("Sidekick is working..."):
            try:
                response = api_request(
                    "POST",
                    f"/sessions/{session_id}/turn",
                    json={"message": message, "success_criteria": success_criteria},
                )
                response.raise_for_status()
                result = response.json()
                st.session_state.history = result["history"]
                st.session_state.todos = result["todos"]
                st.session_state.paused = result["paused"]
                st.rerun()
            except httpx.HTTPStatusError as error:
                st.error(error.response.json().get("detail", "Sidekick request failed"))
            except httpx.HTTPError as error:
                st.error(f"Sidekick request failed: {error}")
