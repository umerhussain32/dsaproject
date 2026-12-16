import threading
import queue
import time
import uuid
import streamlit as st
from groq import Groq

# --- Streamlit Page Setup ---
st.set_page_config(page_title="Queue vs Stack Text Generator", page_icon="⚡")

MODEL_NAME = "openai/gpt-oss-20b"
MAX_PROMPT_CHARS = 100       # longest prompt one user may send
MAX_WAITING = 20             # most prompts allowed to wait in one structure
SUBMIT_COOLDOWN = 1          # seconds a user must wait between submits
BACKEND_TIMER = 2.5          # hidden backend timer (seconds)
STACK_QUIET = 3.5            # stack auto-pops after this many quiet seconds
MAX_PENDING = {"queue": 1, "stack": 5}  # per user, per tab


# --- Background worker: serves the queue tab and stack tab in turns ---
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
        # Wait for ready work. Queue jobs are always ready.
        # Stack jobs become ready automatically once no new prompt
        # has been pushed for STACK_QUIET seconds - the collect
        # window lets pushes pile up at human typing speed, then
        # the stack drains newest-first (LIFO) on its own.
        with system["cond"]:
            while True:
                has_queue = not system["queue"].empty()
                stack_ready = bool(system["stack"]) and (
                    system["stack_draining"]
                    or time.time() - system["stack_last_push"] >= STACK_QUIET
                )
                if has_queue or stack_ready:
                    break
                if system["stack"]:
                    # Wake up when the quiet window ends
                    timeout = STACK_QUIET - (time.time() - system["stack_last_push"])
                    system["cond"].wait(timeout=max(0.05, timeout))
                else:
                    system["cond"].wait()

        # Hidden backend timer before taking the job
        time.sleep(BACKEND_TIMER)

        with system["cond"]:
            has_queue = not system["queue"].empty()
            has_stack = bool(system["stack"]) and (
                system["stack_draining"]
                or time.time() - system["stack_last_push"] >= STACK_QUIET
            )

            if not has_queue and not has_stack:
                continue

            # If both tabs have waiting prompts, serve them in turns
            if has_queue and has_stack:
                source = system["turn"]
                system["turn"] = "stack" if source == "queue" else "queue"
            elif has_queue:
                source = "queue"
            else:
                source = "stack"

            if source == "queue":
                job = system["queue"].get_nowait()  # FIFO: oldest first
            else:
                job = system["stack"].pop()         # LIFO: newest first
                # Keep draining the rest of this batch without
                # another quiet wait; stop when stack is empty
                system["stack_draining"] = bool(system["stack"])

        process_job(system, job)
        if source == "queue":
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
        "queue": queue.Queue(),   # QUEUE tab: first in, first out
        "stack": [],              # STACK tab: list as stack, last in, first out
        "jobs": {},               # job_id -> job dict
        "lock": threading.Lock(),
        "cond": threading.Condition(),
        "turn": "queue",          # whose turn when both tabs are waiting
        "stack_last_push": 0.0,   # when the last stack prompt was pushed
        "stack_draining": False,  # True while a stack batch auto-pops
        "api_key": None,
    }
    worker = threading.Thread(target=worker_loop, args=(system,), daemon=True)
    worker.start()
    return system


system = get_global_system()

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
if "answers" not in st.session_state:
    st.session_state.answers = {"queue": [], "stack": []}
if "recorded_ids" not in st.session_state:
    st.session_state.recorded_ids = set()
if "last_submit_at" not in st.session_state:
    st.session_state.last_submit_at = 0.0

# --- UI Interface ---
st.title("⚡ Queue vs Stack Text Generator (`openai/gpt-oss-20b`)")
st.write("Two tabs, two data structures. **Queue tab:** first in, first out. **Stack tab:** last in, first out. Answers come from **Groq API** with streaming, limited to **1000 tokens**.")

# Sidebar status
st.sidebar.success("🔒 API Key loaded securely from Secrets")
st.sidebar.info(f"**Model:** `{MODEL_NAME}`\n\n**Max Token Limit:** `1000 tokens`")


def waiting_count(source):
    if source == "queue":
        return system["queue"].qsize()
    with system["cond"]:
        return len(system["stack"])


def submit_area(source):
    """Prompt form + checks + putting the job into queue or stack."""
    with st.form(key=f"{source}_form"):
        user_prompt = st.text_area(
            "Enter your Prompt / Query:",
            placeholder="e.g. Explain quantum computing in simple terms.",
            height=100,
            max_chars=MAX_PROMPT_CHARS,
            key=f"{source}_prompt",
        )
        submit = st.form_submit_button("Submit Prompt")

    if not submit:
        return

    prompt = (user_prompt or "").strip()
    my_jobs = [system["jobs"].get(jid) for jid in st.session_state.my_job_ids]
    my_pending = [j for j in my_jobs
                  if j and j["source"] == source and j["status"] in ("waiting", "processing")]

    if not prompt:
        st.warning("Please write a prompt first.")
    elif len(my_pending) >= MAX_PENDING[source]:
        st.warning(f"You already have {len(my_pending)} prompt(s) waiting in this tab. Please wait.")
    elif time.time() - st.session_state.last_submit_at < SUBMIT_COOLDOWN:
        wait = int(SUBMIT_COOLDOWN - (time.time() - st.session_state.last_submit_at)) + 1
        st.warning(f"Please wait {wait} seconds before submitting again.")
    elif waiting_count(source) >= MAX_WAITING:
        st.warning("This structure is full right now. Please try again in a minute.")
    else:
        job = {
            "id": uuid.uuid4().hex,
            "owner": st.session_state.session_id,
            "source": source,          # "queue" tab or "stack" tab
            "prompt": prompt,
            "status": "waiting",
            "response": "",
            "error": "",
            "created_at": time.time(),
            "finished_at": None,
        }
        with system["lock"]:
            system["jobs"][job["id"]] = job
        with system["cond"]:
            if source == "queue":
                system["queue"].put(job)    # join the back of the line
            else:
                system["stack"].append(job)  # PUSH onto the stack
                system["stack_last_push"] = time.time()
            system["cond"].notify()          # wake the worker
        st.session_state.my_job_ids.append(job["id"])
        st.session_state.last_submit_at = time.time()
        st.rerun()


def render_live(source):
    """Status, my waiting/processing jobs, and my answers for one tab."""
    with system["lock"]:
        all_jobs = list(system["jobs"].values())
    waiting = [j for j in all_jobs if j["source"] == source and j["status"] == "waiting"]
    processing = [j for j in all_jobs if j["source"] == source and j["status"] == "processing"]

    name = "Queue" if source == "queue" else "Stack"
    if processing:
        st.warning(f"⏳ **{name} status:** Processing... Waiting in {name.lower()}: **{len(waiting)}**")
    else:
        st.info(f"🟢 **{name} status:** Idle. Waiting in {name.lower()}: **{len(waiting)}**")

    if source == "stack":
        # Show my prompts sitting on the stack, top first
        my_waiting = [j for j in waiting
                      if j["owner"] == st.session_state.session_id]
        my_waiting.sort(key=lambda j: j["created_at"], reverse=True)
        if my_waiting:
            st.markdown("**Your stack (top = answered first):**")
            for index, job in enumerate(my_waiting):
                tag = "⬆ TOP" if index == 0 else f"   {index + 1}"
                st.write(f"{tag} · `{job['prompt']}`")
            if system["stack_draining"]:
                st.write("▶ Auto-popping the stack, newest first...")
            else:
                st.write("⏳ Collecting pushes... auto-pops newest first a few seconds after your last push.")

    for job_id in st.session_state.my_job_ids:
        job = system["jobs"].get(job_id)
        if job is None or job["source"] != source:
            continue
        if job["status"] == "waiting" and source == "queue":
            # FIFO: older prompts are ahead of you
            ahead = sum(1 for j in waiting if j["created_at"] < job["created_at"])
            st.write(f"🕐 Your prompt is waiting. Prompts ahead of you: **{ahead}**")
            st.write(f"**Prompt:** `{job['prompt']}`")
        elif job["status"] == "processing":
            st.markdown("### 💬 Generated Response")
            st.write(f"**Prompt:** `{job['prompt']}`")
            st.markdown(job["response"] or "⚡ Streaming response...")
        elif job["status"] in ("done", "error") and job_id not in st.session_state.recorded_ids:
            st.session_state.recorded_ids.add(job_id)
            st.session_state.answers[source].append({
                "prompt": job["prompt"],
                "response": job["response"],
                "error": job["error"],
                "finished_at": job["finished_at"] or 0,
            })

    # Answers in the true order they were processed (first finished
    # on top) - so queue tab shows oldest first, stack tab shows
    # newest-pushed first.
    ordered_answers = sorted(st.session_state.answers[source],
                             key=lambda item: item["finished_at"])
    for item in ordered_answers:
        st.divider()
        st.markdown("### 💬 Response")
        st.write(f"**Prompt:** `{item['prompt']}`")
        if item["error"]:
            st.error(item["error"])
        if item["response"]:
            st.markdown(item["response"])


@st.fragment(run_every=1)
def queue_live():
    render_live("queue")


@st.fragment(run_every=1)
def stack_live():
    render_live("stack")


# --- The two tabs ---
tab_queue, tab_stack = st.tabs(["📥 Queue (FIFO)", "🥞 Stack (LIFO)"])

with tab_queue:
    st.write("**Queue — first in, first out.** Like a line at a shop: whoever submitted first is answered first. You can have 1 prompt waiting here.")
    submit_area("queue")
    queue_live()

with tab_stack:
    st.write("**Stack — last in, first out.** Like plates: push up to 5 prompts one after another. A few seconds after your last push, the stack auto-pops — newest prompt answered first, oldest last.")
    submit_area("stack")
    stack_live()
