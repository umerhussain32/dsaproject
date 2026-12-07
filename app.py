import os
import subprocess
import stat
import threading
import queue
import time
import streamlit as st
from groq import Groq

# --- Streamlit Page Setup ---
st.set_page_config(
    page_title="PromptQueue AI — Streaming C++ Queue with GPT-OSS-20B",
    page_icon="⚡",
    layout="wide",
    initial_sidebar_state="expanded",
)

# --- Premium Theme (custom CSS) ---
st.markdown(
    """
    <style>
    @import url('https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@400;500;600;700;800&display=swap');

    html, body, [class*="css"] { font-family: 'Plus Jakarta Sans', sans-serif; }

    .stApp {
        background:
            radial-gradient(1100px 500px at 85% -10%, rgba(245,185,33,.14), transparent 60%),
            radial-gradient(900px 600px at -10% 20%, rgba(64,93,230,.20), transparent 55%),
            linear-gradient(160deg, #070d1a 0%, #0b1626 55%, #0a1120 100%);
        color: #e8eef7;
    }
    .block-container { max-width: 980px; padding-top: 2.2rem; padding-bottom: 3rem; }

    /* hide Streamlit's own chrome for a clean app feel */
    #MainMenu, footer, header[data-testid="stHeader"] { visibility: hidden; }
    div[data-testid="stToolbar"] { display: none; }

    /* hero header */
    .hero {
        background: linear-gradient(135deg, rgba(255,255,255,.07), rgba(255,255,255,.02));
        border: 1px solid rgba(255,255,255,.10);
        border-radius: 22px;
        padding: 34px 36px 28px;
        box-shadow: 0 24px 60px rgba(0,0,0,.45);
        backdrop-filter: blur(8px);
        margin-bottom: 26px;
    }
    .hero .badge {
        display: inline-block; font-size: 12px; font-weight: 700; letter-spacing: .14em;
        color: #0b1626; background: linear-gradient(90deg, #f5b921, #ffd94d);
        padding: 6px 12px; border-radius: 999px; text-transform: uppercase;
    }
    .hero h1 {
        font-size: 40px; line-height: 1.12; margin: 16px 0 10px; font-weight: 800;
        background: linear-gradient(90deg, #ffffff 20%, #ffd94d 55%, #f5b921 80%);
        -webkit-background-clip: text; background-clip: text; color: transparent;
    }
    .hero p { color: #a9bcd4; font-size: 16px; margin: 0; max-width: 640px; }
    .hero .chips { margin-top: 18px; display: flex; gap: 8px; flex-wrap: wrap; }
    .hero .chip {
        font-size: 12.5px; font-weight: 600; color: #dbe6f5;
        border: 1px solid rgba(255,255,255,.16); background: rgba(255,255,255,.05);
        padding: 6px 12px; border-radius: 999px;
    }

    /* form card */
    div[data-testid="stForm"] {
        background: linear-gradient(160deg, rgba(255,255,255,.06), rgba(255,255,255,.02));
        border: 1px solid rgba(255,255,255,.10);
        border-radius: 20px; padding: 26px 26px 10px;
        box-shadow: 0 18px 44px rgba(0,0,0,.38);
    }
    textarea {
        background: rgba(7,13,26,.65) !important; color: #eef4fc !important;
        border: 1px solid rgba(255,255,255,.16) !important; border-radius: 14px !important;
        font-size: 15.5px !important;
    }
    textarea:focus { border-color: #f5b921 !important; box-shadow: 0 0 0 3px rgba(245,185,33,.22) !important; }

    /* submit button */
    div[data-testid="stForm"] button, .stButton > button {
        background: linear-gradient(90deg, #f5b921, #ffcf4d) !important;
        color: #14100a !important; font-weight: 800 !important; font-size: 15.5px !important;
        border: none !important; border-radius: 12px !important;
        padding: 12px 26px !important; width: 100%;
        box-shadow: 0 12px 28px rgba(245,185,33,.28);
        transition: transform .15s ease, box-shadow .15s ease;
    }
    div[data-testid="stForm"] button:hover, .stButton > button:hover {
        transform: translateY(-1px); box-shadow: 0 16px 34px rgba(245,185,33,.36);
    }

    /* status bar + alerts */
    div[data-testid="stAlert"] {
        border-radius: 14px; border: 1px solid rgba(255,255,255,.12);
        backdrop-filter: blur(6px);
    }

    /* sidebar */
    section[data-testid="stSidebar"] {
        background: linear-gradient(180deg, #0a1424, #081020);
        border-right: 1px solid rgba(255,255,255,.08);
    }
    section[data-testid="stSidebar"] * { color: #cfddF0; }

    /* response text */
    .stMarkdown, .stWrite, p, li { color: #dbe6f5; }
    h2, h3 { color: #ffffff !important; }
    code { color: #ffd94d !important; background: rgba(245,185,33,.10) !important; border-radius: 6px; }
    hr { border-color: rgba(255,255,255,.12) !important; }
    ::-webkit-scrollbar { width: 10px; } ::-webkit-scrollbar-thumb { background: #26334d; border-radius: 8px; }
    </style>
    """,
    unsafe_allow_html=True,
)

# Paths for C++ compilation
CPP_SOURCE = "cpp_queue.cpp"
CPP_EXEC = "./cpp_queue.exe" if os.name == "nt" else "./cpp_queue"

# --- Automatic C++ Compilation Helper ---
def ensure_cpp_compiled():
    if not os.path.exists(CPP_EXEC):
        if not os.path.exists(CPP_SOURCE):
            st.error(f"Source file `{CPP_SOURCE}` missing from repository.")
            st.stop()

        compile_res = subprocess.run(
            ["g++", "-O2", CPP_SOURCE, "-o", CPP_EXEC],
            capture_output=True,
            text=True
        )
        if compile_res.returncode != 0:
            st.error(f"Compilation Error:\n{compile_res.stderr}")
            st.stop()

        # Grant execution permissions on Linux/macOS
        if os.name != "nt":
            st_mode = os.stat(CPP_EXEC).st_mode
            os.chmod(CPP_EXEC, st_mode | stat.S_IEXEC)

ensure_cpp_compiled()

# --- Retrieve Groq API Key from Streamlit Secrets ---
def get_groq_api_key():
    if "GROQ_API_KEY" in st.secrets:
        return st.secrets["GROQ_API_KEY"]
    else:
        st.error("🔑 `GROQ_API_KEY` not found in Streamlit Secrets! Please configure `.streamlit/secrets.toml` or Streamlit Cloud Secrets.")
        st.stop()

# Load API key automatically
groq_api_key = get_groq_api_key()

# --- Shared Global Memory across all connected devices ---
@st.cache_resource
def get_global_queue_system():
    return {
        "global_queue": queue.Queue(),
        "processing_lock": threading.Lock()
    }

global_system = get_global_queue_system()
global_queue = global_system["global_queue"]
processing_lock = global_system["processing_lock"]

# --- Helper function for C++ queue execution ---
def process_prompt_with_cpp(prompt: str) -> str:
    cpp_stdin = f"1\n{prompt}\n"

    process = subprocess.run(
        [CPP_EXEC],
        input=cpp_stdin,
        text=True,
        capture_output=True
    )

    if process.returncode != 0:
        raise RuntimeError(f"C++ Execution Error: {process.stderr}")

    return process.stdout.strip()

# --- Session State Initializations ---
if "pending_timer_prompt" not in st.session_state:
    st.session_state.pending_timer_prompt = None
if "last_prompt" not in st.session_state:
    st.session_state.last_prompt = None
if "last_response" not in st.session_state:
    st.session_state.last_response = ""

# --- Hero Header ---
st.markdown(
    """
    <div class="hero">
        <span class="badge">DSA Project · Live</span>
        <h1>⚡ Streaming Text Generator</h1>
        <p>Prompts are managed globally through a real C++ <b>std::queue</b> engine and
        answered by Groq with live streaming output, limited to 1000 tokens per response.</p>
        <div class="chips">
            <span class="chip">🧠 openai/gpt-oss-20b</span>
            <span class="chip">⚙️ C++ std::queue</span>
            <span class="chip">🌊 Streaming output</span>
            <span class="chip">🎯 1000 token limit</span>
        </div>
    </div>
    """,
    unsafe_allow_html=True,
)

# Sidebar status
MODEL_NAME = "openai/gpt-oss-20b"
st.sidebar.markdown("## ⚡ PromptQueue AI")
st.sidebar.success("🔒 API Key loaded securely from Secrets")
st.sidebar.info(f"**Model:** `{MODEL_NAME}`\n\n**Max Token Limit:** `1000 tokens`")
st.sidebar.markdown("---")
st.sidebar.caption("Queue engine: C++ `std::queue` · FIFO order · one request processed at a time, shared across all connected devices.")

# Input Form
with st.form(key="prompt_input_form"):
    user_prompt = st.text_area("Enter your Prompt / Query:", placeholder="e.g. Explain quantum computing in simple terms.", height=120)
    submit = st.form_submit_button("🚀 Submit Prompt")

if submit and user_prompt:
    st.session_state.pending_timer_prompt = user_prompt
    st.rerun()

# --- Hidden Backend Timer (2.5 Seconds) ---
# The timer still runs in the backend exactly as before.
# Only its visual messages are removed - nothing about it is shown.
if st.session_state.pending_timer_prompt:
    active_prompt = st.session_state.pending_timer_prompt

    time.sleep(2.5)

    # Send prompt to the shared C++ queue
    global_queue.put(active_prompt)

    st.session_state.pending_timer_prompt = None
    st.rerun()

# --- Queue Status Bar ---
q_count = global_queue.qsize()
if processing_lock.locked():
    st.warning(f"⏳ **Status:** Processing text generation... Requests waiting in queue: **{q_count}**")
else:
    st.info(f"🟢 **Status:** System idle. Requests waiting in queue: **{q_count}**")

# --- Stream Processing from C++ Queue ---
if not global_queue.empty():
    st.write("---")
    status_placeholder = st.empty()

    with processing_lock:
        if not global_queue.empty():
            current_prompt = global_queue.get()

            try:
                # 1. Process via C++ Queue Engine
                status_placeholder.write("⚙️ Routing prompt through C++ `std::queue`...")
                cpp_processed_prompt = process_prompt_with_cpp(current_prompt)

                status_placeholder.write(f"⚡ Streaming response from `{MODEL_NAME}`...")

                # 2. Setup Groq Client with Secret Key and Streaming
                client = Groq(api_key=groq_api_key)

                response_stream = client.chat.completions.create(
                    model=MODEL_NAME,
                    messages=[
                        {"role": "system", "content": "You are a helpful assistant. Provide detailed and accurate responses within the given token limit."},
                        {"role": "user", "content": cpp_processed_prompt}
                    ],
                    temperature=0.7,
                    max_tokens=1000, # Strict 1000 token output limit per response
                    stream=True      # Enables real-time streaming
                )

                # Container for real-time text output
                st.markdown("### 💬 Generated Response")
                st.write(f"**Prompt:** `{cpp_processed_prompt}`")

                # Generator function to yield streaming text chunks
                def stream_response():
                    full_text = ""
                    for chunk in response_stream:
                        if chunk.choices[0].delta.content:
                            content = chunk.choices[0].delta.content
                            full_text += content
                            yield content
                    st.session_state.last_response = full_text

                # Render live streaming text block
                st.write_stream(stream_response)
                st.session_state.last_prompt = cpp_processed_prompt

                status_placeholder.success("✅ Completed text generation!")

            except Exception as e:
                status_placeholder.error(f"Error during processing: {e}")
            finally:
                global_queue.task_done()
                time.sleep(1)
                st.rerun()

# --- Display Last Completed Response ---
elif st.session_state.last_response:
    st.divider()
    st.markdown("### 💬 Last Response")
    st.write(f"**Prompt:** `{st.session_state.last_prompt}`")
    st.markdown(st.session_state.last_response)
