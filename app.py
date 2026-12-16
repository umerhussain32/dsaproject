import os
import subprocess
import stat
import threading
import queue
import time
import uuid
import streamlit as st
from groq import Groq

# --- Streamlit Page Setup ---
st.set_page_config(page_title="Streaming C++ Queue with GPT-OSS-20B", page_icon="⚡")

MODEL_NAME = "openai/gpt-oss-20b"
MAX_PROMPT_CHARS = 2000      # longest prompt one user may send
MAX_QUEUE_SIZE = 20          # most prompts allowed to wait at once
SUBMIT_COOLDOWN = 10         # seconds a user must wait between submits
BACKEND_TIMER = 2.5          # hidden backend timer (seconds)

# Paths for C++ compilation
CPP_SOURCE = "cpp_queue.cpp"
CPP_EXEC = "./cpp_queue.exe" if os.name == "nt" else "./cpp_queue"


# --- C++ queue protocol (length-prefixed, multi-line safe) ---
def encode_batch(jobs):
    """jobs: list of (id, prompt). Returns bytes for the C++ program."""
    parts = [f"{len(jobs)}\n".encode()]
    for job_id, prompt in jobs:
        for field in (job_id, prompt):
            data = field.encode("utf-8")
            parts.append(f"{len(data)}\n".encode())
            parts.append(data)
            parts.append(b"\n")
    return b"".join(parts)


def decode_batch(data):
    """Parse the C++ program output back into [(id, prompt), ...]."""
    pos = 0

    def read_field():
        nonlocal pos
        end = data.index(b"\n", pos)
        length = int(data[pos:end])
        pos = end + 1
        field = data[pos:pos + length].decode("utf-8")
        pos += length + 1  # skip the trailing newline
        return field

    end = data.index(b"\n", pos)
    count = int(data[pos:end])
    pos = end + 1
    return [(read_field(), read_field()) for _ in range(count)]


def cpp_queue_order(jobs):
    """Send the whole waiting batch through the C++ std::queue.

    Returns the job ids in FIFO order (first in, first out).
    """
    process = subprocess.run(
        [CPP_EXEC],
        input=encode_batch(jobs),
        capture_output=True,
        timeout=15,
    )
    if process.returncode != 0:
        raise RuntimeError("C++ queue program failed")
    ordered = decode_batch(process.stdout)
    if sorted(job_id for job_id, _ in ordered) != sorted(job_id for job_id, _ in jobs):
        raise RuntimeError("C++ queue returned wrong jobs")
    return [job_id for job_id, _ in ordered]


# --- Automatic C++ Compilation (once, under a lock, atomic) ---
def compile_cpp():
    """Compile cpp_queue.cpp if the binary is missing or stale.

    Returns (ok, error_text). Compiles to a temp file first and
    renames it, so two visitors can never corrupt the binary.
    """
    if not os.path.exists(CPP_SOURCE):
        return False, f"Source file `{CPP_SOURCE}` missing from repository."
    if os.path.exists(CPP_EXEC) and os.path.getmtime(CPP_EXEC) >= os.path.getmtime(CPP_SOURCE):
        return True, ""

    tmp_exec = CPP_EXEC + ".tmp"
    compile_res = subprocess.run(
        ["g++", "-O2", CPP_SOURCE, "-o", tmp_exec],
        capture_output=True,
        text=True,
    )
    if compile_res.returncode != 0:
        return False, compile_res.stderr
    if os.name != "nt":
        st_mode = os.stat(tmp_exec).st_mode
        os.chmod(tmp_exec, st_mode | stat.S_IEXEC)
    os.replace(tmp_exec, CPP_EXEC)
    return True, ""


# --- Background worker: owns the queue, processes jobs itself ---
def process_job(system, job):
    job["status"] = "processing"
    try:
        client = Groq(api_key=system["api_key"])
        response_stream = client.chat.completions.create(
            model=MODEL_NAME,
            messages=[
                {"role": "system", "content": "You are a helpful assistant. Provide detailed and accurate responses within the given token limit."},
                {"role": "user", "content": job["prompt"]},
            ],
            temperature=0.7,
            max_tokens=1000,  # Strict 1000 token output limit per response
            stream=True,      # Enables real-time streaming
        )
        full_text = ""
        for chunk in response_stream:
            if not chunk.choices:
                continue
            content = chunk.choices[0].delta.content
            if content:
                full_text += content
                job["response"] = full_text  # partial answer visible live
        job["response"] = full_text
        job["status"] = "done"
    except Exception:
        # Friendly message for the user; partial answer is kept.
        job["error"] = "The AI service could not finish this request. Please try again."
        job["status"] = "error"
    job["finished_at"] = time.time()


def worker_loop(system):
    while True:
        first = system["queue"].get()
        batch = [first]

        # Hidden backend timer: wait 2.5s, collecting every other
        # prompt that arrives meanwhile into the same batch.
        # (The timer runs here in the worker, so no page freezes.)
        deadline = time.time() + BACKEND_TIMER
        while time.time() < deadline:
            try:
                batch.append(system["queue"].get(timeout=max(0.0, deadline - time.time())))
            except queue.Empty:
                break
        while True:  # drain anything else already waiting
            try:
                batch.append(system["queue"].get_nowait())
            except queue.Empty:
                break

        # The C++ std::queue decides the FIFO processing order
        # for the whole batch.
        try:
            ordered_ids = cpp_queue_order([(job["id"], job["prompt"]) for job in batch])
            by_id = {job["id"]: job for job in batch}
            ordered = [by_id[job_id] for job_id in ordered_ids]
        except Exception:
            ordered = batch  # fallback: arrival order

        for job in ordered:
            process_job(system, job)
            system["queue"].task_done()

        # Forget finished jobs older than 1 hour (memory cleanup)
        cutoff = time.time() - 3600
        with system["lock"]:
            old = [jid for jid, j in system["jobs"].items()
                   if j["status"] in ("done", "error") and j.get("finished_at", 0) < cutoff]
            for jid in old:
                del system["jobs"][jid]


# --- Shared Global Memory across all connected devices ---
@st.cache_resource
def get_global_system():
    system = {
        "queue": queue.Queue(),
        "jobs": {},                      # job_id -> job dict
        "lock": threading.Lock(),
        "compile_lock": threading.Lock(),
        "compiled": None,                # None = not tried yet
        "compile_error": "",
        "api_key": None,
    }
    worker = threading.Thread(target=worker_loop, args=(system,), daemon=True)
    worker.start()
    return system


system = get_global_system()

# Compile the C++ queue once (locked, so no race between visitors)
with system["compile_lock"]:
    if system["compiled"] is None:
        ok, error_text = compile_cpp()
        system["compiled"] = ok
        system["compile_error"] = error_text
if not system["compiled"]:
    st.error(f"Compilation Error:\n{system['compile_error']}")
    st.stop()

# --- Retrieve Groq API Key from Streamlit Secrets ---
if "GROQ_API_KEY" in st.secrets:
    system["api_key"] = st.secrets["GROQ_API_KEY"]
else:
    st.error("🔑 `GROQ_API_KEY` not found in Streamlit Secrets! Please configure `.streamlit/secrets.toml` or Streamlit Cloud Secrets.")
    st.stop()

# --- Per-user session state (each visitor sees only their own work) ---
if "session_id" not in st.session_state:
    st.session_state.session_id = uuid.uuid4().hex
if "my_job_ids" not in st.session_state:
    st.session_state.my_job_ids = []
if "history" not in st.session_state:
    st.session_state.history = []        # finished {prompt, response, error}
if "recorded_ids" not in st.session_state:
    st.session_state.recorded_ids = set()
if "last_submit_at" not in st.session_state:
    st.session_state.last_submit_at = 0.0

# --- UI Interface ---
st.title("⚡ Streaming Text Generator (`openai/gpt-oss-20b`)")
st.write("Prompts wait in a **C++ `std::queue`** (first in, first out) and are processed using **Groq API** with streaming text output limited to **1000 tokens**.")

# Sidebar status
st.sidebar.success("🔒 API Key loaded securely from Secrets")
st.sidebar.info(f"**Model:** `{MODEL_NAME}`\n\n**Max Token Limit:** `1000 tokens`")

# Input Form
with st.form(key="prompt_input_form"):
    user_prompt = st.text_area(
        "Enter your Prompt / Query:",
        placeholder="e.g. Explain quantum computing in simple terms.",
        height=120,
        max_chars=MAX_PROMPT_CHARS,
    )
    submit = st.form_submit_button("Submit Prompt")

if submit:
    prompt = (user_prompt or "").strip()
    my_jobs = [system["jobs"].get(jid) for jid in st.session_state.my_job_ids]
    my_pending = [j for j in my_jobs if j and j["status"] in ("waiting", "processing")]

    if not prompt:
        st.warning("Please write a prompt first.")
    elif my_pending:
        st.warning("Your previous prompt is still in the queue. Please wait for its answer.")
    elif time.time() - st.session_state.last_submit_at < SUBMIT_COOLDOWN:
        wait = int(SUBMIT_COOLDOWN - (time.time() - st.session_state.last_submit_at)) + 1
        st.warning(f"Please wait {wait} seconds before submitting again.")
    elif system["queue"].qsize() >= MAX_QUEUE_SIZE:
        st.warning("The queue is full right now. Please try again in a minute.")
    else:
        job = {
            "id": uuid.uuid4().hex,
            "owner": st.session_state.session_id,
            "prompt": prompt,
            "status": "waiting",
            "response": "",
            "error": "",
            "created_at": time.time(),
            "finished_at": None,
        }
        with system["lock"]:
            system["jobs"][job["id"]] = job
        system["queue"].put(job)
        st.session_state.my_job_ids.append(job["id"])
        st.session_state.last_submit_at = time.time()
        st.rerun()


# --- Live status + my answers (auto-refreshes every second) ---
@st.fragment(run_every=1)
def live_area():
    with system["lock"]:
        all_jobs = list(system["jobs"].values())
    waiting = [j for j in all_jobs if j["status"] == "waiting"]
    processing = [j for j in all_jobs if j["status"] == "processing"]

    if processing:
        st.warning(f"⏳ **Status:** Processing text generation... Requests waiting in queue: **{len(waiting)}**")
    else:
        st.info(f"🟢 **Status:** System idle. Requests waiting in queue: **{len(waiting)}**")

    # My current job (waiting / processing) with live partial answer
    for job_id in st.session_state.my_job_ids:
        job = system["jobs"].get(job_id)
        if job is None:
            continue
        if job["status"] == "waiting":
            ahead = sum(1 for j in waiting if j["created_at"] < job["created_at"])
            st.write(f"🕐 Your prompt is in the queue. Prompts ahead of you: **{ahead}**")
            st.write(f"**Prompt:** `{job['prompt']}`")
        elif job["status"] == "processing":
            st.markdown("### 💬 Generated Response")
            st.write(f"**Prompt:** `{job['prompt']}`")
            st.markdown(job["response"] or "⚡ Streaming response...")
        elif job["status"] in ("done", "error") and job_id not in st.session_state.recorded_ids:
            st.session_state.recorded_ids.add(job_id)
            st.session_state.history.append({
                "prompt": job["prompt"],
                "response": job["response"],
                "error": job["error"],
            })

    # My finished answers (history, newest first)
    for item in reversed(st.session_state.history):
        st.divider()
        st.markdown("### 💬 Response")
        st.write(f"**Prompt:** `{item['prompt']}`")
        if item["error"]:
            st.error(item["error"])
        if item["response"]:
            st.markdown(item["response"])


live_area()
