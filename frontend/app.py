import os
import time
import requests
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
from bs4 import BeautifulSoup
import streamlit as st

# Auto-detect Docker environment vs local localhost
API = os.getenv("API_URL", "http://backend:8000" if os.path.exists("/.dockerenv") else "http://localhost:8000")

# ---------------- PAGE CONFIG & STYLES ----------------
st.set_page_config(
    page_title="CodeMentor AI | Smart DSA Reviewer",
    page_icon="🧠",
    layout="wide",
    initial_sidebar_state="expanded"
)

# Custom CSS for modern dark-slate UI
CUSTOM_CSS = """
<style>
    /* Global font & clean spacing */
    @import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&display=swap');
    html, body, [class*="css"] {
        font-family: 'Inter', sans-serif;
    }

    /* Metric cards styling */
    div[data-testid="stMetric"] {
        background: rgba(30, 41, 59, 0.6);
        border: 1px solid rgba(148, 163, 184, 0.15);
        border-radius: 12px;
        padding: 12px 16px;
        box-shadow: 0 4px 6px -1px rgba(0, 0, 0, 0.1);
    }
    div[data-testid="stMetricLabel"] {
        font-size: 0.85rem !important;
        color: #94a3b8 !important;
        font-weight: 500;
    }
    div[data-testid="stMetricValue"] {
        font-size: 1.6rem !important;
        font-weight: 700 !important;
        color: #f8fafc !important;
    }

    /* Review Card Containers */
    .review-container {
        border-radius: 14px;
        border: 1px solid #334155;
        background: #0f172a;
        padding: 20px;
        margin-bottom: 20px;
    }
    .badge-pattern {
        background: #4338ca;
        color: #e0e7ff;
        padding: 4px 10px;
        border-radius: 20px;
        font-size: 0.8rem;
        font-weight: 600;
        display: inline-block;
    }
    .card-mistake {
        background: rgba(239, 68, 68, 0.1);
        border-left: 4px solid #ef4444;
        padding: 12px 16px;
        border-radius: 0 8px 8px 0;
        margin: 10px 0;
    }
    .card-complexity {
        background: rgba(245, 158, 11, 0.1);
        border-left: 4px solid #f59e0b;
        padding: 12px 16px;
        border-radius: 0 8px 8px 0;
        margin: 10px 0;
    }
    .card-reminder {
        background: rgba(16, 185, 129, 0.1);
        border-left: 4px solid #10b981;
        padding: 12px 16px;
        border-radius: 0 8px 8px 0;
        margin: 10px 0;
    }

    /* Flashcard interactive container */
    .flashcard-box {
        background: #1e293b;
        border: 1px solid #334155;
        border-radius: 12px;
        padding: 18px;
        margin-bottom: 12px;
        transition: transform 0.2s ease, border-color 0.2s ease;
    }
    .flashcard-box:hover {
        border-color: #6366f1;
        transform: translateY(-2px);
    }

    /* Status Pills */
    .status-fresh {
        background: #065f46;
        color: #a7f3d0;
        padding: 3px 8px;
        border-radius: 12px;
        font-size: 0.75rem;
        font-weight: 600;
    }
    .status-revise {
        background: #92400e;
        color: #fde68a;
        padding: 3px 8px;
        border-radius: 12px;
        font-size: 0.75rem;
        font-weight: 600;
    }
    .status-forgotten {
        background: #991b1b;
        color: #fecaca;
        padding: 3px 8px;
        border-radius: 12px;
        font-size: 0.75rem;
        font-weight: 600;
    }

    /* Tab styling */
    button[data-baseweb="tab"] {
        font-weight: 600;
        font-size: 0.95rem;
        padding: 10px 20px;
    }
</style>
"""
st.markdown(CUSTOM_CSS, unsafe_allow_html=True)

# ---------------- SESSION STATE INITIALIZATION ----------------
SESSION_DEFAULTS = {
    "token": None,
    "user_email": None,
    "last_review": None,
    "last_review_title": None,
    "review_loading": False,
    "problem": None,
    "active_slug": "two-sum",
    "selected_lang": "python"
}
for key, default in SESSION_DEFAULTS.items():
    if key not in st.session_state:
        st.session_state[key] = default


# ---------------- HTTP HELPER FUNCTIONS ----------------
def safe_get(endpoint: str, headers: dict):
    """Executes a defensive GET request with timeout and error capture."""
    try:
        url = f"{API}{endpoint}"
        r = requests.get(url, headers=headers, timeout=6)
        if r.status_code == 200:
            return r.json()
    except Exception:
        pass
    return []


def check_api_health():
    """Pings backend root or metrics to verify connectivity."""
    try:
        res = requests.get(f"{API}/metrics", timeout=2)
        return res.status_code == 200
    except Exception:
        return False


def parse_review(text: str):
    """
    Bulletproof token-based review extractor.
    Extracts text between MISTAKE, PATTERN, COMPLEXITY, REMINDER, and CORRECTED CODE.
    """
    import re
    if not text:
        return ("", "", "", "", "")

    headers = ["MISTAKE", "PATTERN", "COMPLEXITY", "REMINDER", "CORRECTED CODE"]
    parsed = {}

    for field in headers:
        header_pattern = rf"(?:^|\n)\s*(?:\*+|#+)?\s*{re.escape(field)}\s*(?:\*+)?\s*:\s*"
        match = re.search(header_pattern, text, re.IGNORECASE)
        if not match:
            parsed[field] = ""
            continue

        start_pos = match.end()
        remaining = text[start_pos:]

        other_headers = [h for h in headers if h.upper() != field.upper()]
        other_pattern = r"(?:^|\n)\s*(?:\*+|#+)?\s*(?:" + "|".join(other_headers) + r")\s*(?:\*+)?\s*:\s*"
        next_match = re.search(other_pattern, remaining, re.IGNORECASE)

        extracted = remaining[:next_match.start()] if next_match else remaining
        extracted = extracted.strip()
        extracted = re.sub(r"^\*+|\*+$", "", extracted).strip()
        parsed[field] = extracted

    return (
        parsed["MISTAKE"],
        parsed["PATTERN"],
        parsed["COMPLEXITY"],
        parsed["REMINDER"],
        parsed["CORRECTED CODE"]
    )


# ---------------- AUTHENTICATION VIEW ----------------
if not st.session_state.token:
    col_hero, col_auth = st.columns([1.2, 1])

    with col_hero:
        st.markdown("""
        # 🧠 CodeMentor AI
        ### The Intelligent DSA Mentor with Memory
        
        Most programmers repeat the same mistakes on LeetCode because traditional judges only give binary verdicts (**Accepted** vs **Wrong Answer**).
        
        **CodeMentor AI changes that:**
        * 🔍 **Root-Cause Analysis:** Explains *why* your approach failed algorithmically.
        * 🧩 **Pattern Taxonomy:** Normalizes mistake types into 39 foundational DSA categories.
        * 📈 **Spaced Repetition:** Re-schedules weak patterns right before you forget them (1d, 3d, 7d, 14d, 30d).
        * 🃏 **Active Recall Flashcards:** Auto-generates compact mental triggers for interview prep.
        """)
        st.info("💡 Connects your code submissions with FAISS vector search over curated algorithmic invariants.")

    with col_auth:
        with st.container(border=True):
            st.subheader("Account Access")
            auth_mode = st.radio("Choose mode", ["Login", "Register"], horizontal=True, label_visibility="collapsed")
            
            with st.form("auth_form", clear_on_submit=False):
                email = st.text_input("Email address", placeholder="engineer@example.com")
                password = st.text_input("Password", type="password", placeholder="••••••••")
                submit_btn = st.form_submit_button(
                    "Sign In" if auth_mode == "Login" else "Create Account",
                    use_container_width=True,
                    type="primary"
                )

            if submit_btn:
                if not email.strip() or not password.strip():
                    st.error("Please provide both an email and password.")
                else:
                    endpoint = "/login" if auth_mode == "Login" else "/register"
                    try:
                        res = requests.post(f"{API}{endpoint}", json={"email": email, "password": password}, timeout=6)
                        if res.status_code == 200:
                            data = res.json()
                            if auth_mode == "Login":
                                st.session_state.token = data.get("token")
                                st.session_state.user_email = email.strip().lower()
                                st.success("Authentication successful! Loading your dashboard...")
                                st.rerun()
                            else:
                                st.success("Account created successfully! Please switch to Login.")
                        else:
                            st.error(res.json().get("detail", "Authentication failed"))
                    except Exception as err:
                        st.error(f"Cannot reach backend server: {str(err)}")

    st.stop()


# ---------------- LOGGED-IN NAVIGATION ----------------
headers = {"Authorization": f"Bearer {st.session_state.token}"}

# Sidebar Navigation & Stats
with st.sidebar:
    st.markdown("### 🧠 CodeMentor AI")
    user_display = st.session_state.user_email or "Active Learner"
    st.caption(f"Signed in as: **{user_display}**")
    
    # Backend health indicator
    is_healthy = check_api_health()
    if is_healthy:
        st.markdown("<span style='color: #10b981; font-size: 0.85rem;'>● Backend Service Online</span>", unsafe_allow_html=True)
    else:
        st.markdown("<span style='color: #ef4444; font-size: 0.85rem;'>● Backend Offline (Check Docker)</span>", unsafe_allow_html=True)

    st.divider()

    # Quick Stats in Sidebar
    user_rev = safe_get("/revision-today", headers)
    user_redo = safe_get("/redo-list", headers)
    user_flash = safe_get("/flashcards", headers)
    user_heatmap = safe_get("/heatmap", headers)

    st.markdown("#### 🎯 Quick Status")
    c_s1, c_s2 = st.columns(2)
    c_s1.metric("Due Today", len(user_rev))
    c_s2.metric("Redo List", len(user_redo))

    st.divider()

    # Quick LeetCode Problem Presets
    st.markdown("#### ⚡ Popular Practice Presets")
    preset_slugs = {
        "Two Sum": "two-sum",
        "3Sum": "3sum",
        "Valid Parentheses": "valid-parentheses",
        "Trapping Rain Water": "trapping-rain-water",
        "LRU Cache": "lru-cache",
        "Course Schedule": "course-schedule"
    }
    for label, p_slug in preset_slugs.items():
        if st.button(f"📌 {label}", key=f"preset_{p_slug}", use_container_width=True):
            st.session_state.active_slug = p_slug
            try:
                res = requests.get(f"{API}/fetch-problem", params={"slug": p_slug}, timeout=8)
                if res.status_code == 200:
                    st.session_state.problem = res.json()
                    st.rerun()
            except Exception:
                pass

    st.divider()
    if st.button("🚪 Sign Out", use_container_width=True):
        st.session_state.token = None
        st.session_state.user_email = None
        st.session_state.last_review = None
        st.session_state.problem = None
        st.rerun()


# ---------------- TOP METRICS BAR ----------------
st.title("DSA Mastery & AI Review Hub")
m1, m2, m3, m4 = st.columns(4)

with m1:
    st.metric("Revisions Due Today", len(user_rev), help="Patterns scheduled for active review based on forgetting curve")
with m2:
    st.metric("Redo Bookmarks", len(user_redo), help="Problems where previous solution contained anti-patterns")
with m3:
    st.metric("Active Flashcards", len(user_flash), help="Extracted mental triggers across all past mistakes")
with m4:
    decayed = [h for h in user_heatmap if h.get("status") == "Forgotten"]
    st.metric("Forgotten Topics", len(decayed), help="Topics with no practice in over 5 days")

st.write("")

# ---------------- MAIN APPLICATION TABS ----------------
tab_review, tab_revisions, tab_flashcards, tab_analytics = st.tabs([
    "💻 Code Reviewer & Solver",
    "📅 Spaced Revisions & Redo Queue",
    "🃏 Interactive Flashcards",
    "📊 Skill Decay & Analytics"
])


# =========================================================================
# TAB 1: CODE REVIEWER & SOLVER
# =========================================================================
with tab_review:
    col_fetch_input, col_fetch_btn = st.columns([4, 1])
    with col_fetch_input:
        current_slug = st.text_input(
            "Enter LeetCode Problem Slug:",
            value=st.session_state.active_slug,
            placeholder="e.g. two-sum, longest-substring-without-repeating-characters",
            label_visibility="collapsed"
        )
    with col_fetch_btn:
        fetch_clicked = st.button("📥 Fetch Problem", use_container_width=True, type="primary")

    if fetch_clicked and current_slug.strip():
        with st.spinner("Fetching official problem definition from LeetCode..."):
            try:
                res = requests.get(f"{API}/fetch-problem", params={"slug": current_slug.strip()}, timeout=10)
                if res.status_code == 200:
                    st.session_state.problem = res.json()
                    st.session_state.active_slug = current_slug.strip()
                    st.success(f"Loaded: {st.session_state.problem['title']}")
                else:
                    err_msg = res.json().get("detail", "Problem not found")
                    st.error(f"Fetch failed: {err_msg}")
            except Exception as e:
                st.error(f"Cannot connect to LeetCode API: {str(e)}")

    st.write("")

    # Split workspace: Problem statement on Left, Code Editor on Right
    col_problem, col_editor = st.columns([1, 1.2])

    with col_problem:
        with st.container(border=True):
            if st.session_state.problem:
                p = st.session_state.problem
                st.subheader(p["title"])
                
                # Tag Pills
                tags = p.get("topics", [])
                if tags:
                    tag_html = " ".join([f"<span class='badge-pattern'>{t}</span>" for t in tags[:6]])
                    st.markdown(tag_html, unsafe_allow_html=True)
                    st.write("")

                st.link_button(
                    "🌐 View Original on LeetCode",
                    f"https://leetcode.com/problems/{st.session_state.active_slug}/",
                    use_container_width=True
                )
                
                st.divider()
                
                # Clean description text
                raw_desc = p.get("description", "")
                soup = BeautifulSoup(raw_desc, "html.parser")
                clean_desc = soup.get_text()
                st.markdown(f"<div style='max-height: 480px; overflow-y: auto; padding-right: 8px;'>{clean_desc}</div>", unsafe_allow_html=True)
            else:
                st.info("👆 Enter a LeetCode problem slug above or select a preset from the sidebar to begin.")
                st.markdown("""
                **Recommended test problems:**
                - `two-sum` (HashMap / Two Pointer)
                - `valid-parentheses` (Stack)
                - `best-time-to-buy-and-sell-stock` (Greedy / DP)
                """)

    with col_editor:
        with st.container(border=True):
            st.subheader("Your Solution")
            c_lang, c_sample = st.columns([1.5, 1])
            with c_lang:
                lang = st.selectbox("Language", ["python", "cpp", "java", "javascript"], index=0, label_visibility="collapsed")
            with c_sample:
                if st.button("📋 Load Sample Code", use_container_width=True):
                    st.session_state["code_sample"] = """class Solution:
    def twoSum(self, nums: List[int], target: int) -> List[int]:
        # Brute force O(N^2) solution
        for i in range(len(nums)):
            for j in range(i + 1, len(nums)):
                if nums[i] + nums[j] == target:
                    return [i, j]
        return []"""

            # Code text area
            default_val = st.session_state.get("code_sample", "")
            user_code = st.text_area(
                "Paste solution code:",
                value=default_val,
                height=300,
                placeholder="# Paste your implementation here...\nclass Solution:\n    def solve(self): pass",
                label_visibility="collapsed"
            )

            c_sub, c_clear = st.columns([2, 1])
            with c_sub:
                submit_review = st.button("🚀 Analyze & Review Code", type="primary", use_container_width=True)
            with c_clear:
                if st.button("Clear", use_container_width=True):
                    st.session_state["code_sample"] = ""
                    st.session_state.last_review = None
                    st.rerun()

            if submit_review:
                if not st.session_state.problem:
                    st.warning("Please fetch a problem statement first.")
                elif not user_code.strip():
                    st.warning("Please paste your code implementation.")
                else:
                    st.session_state.review_loading = True
                    st.session_state["current_code_payload"] = user_code
                    st.rerun()

    # Async Review Polling Execution
    if st.session_state.review_loading:
        st.divider()
        with st.status("🧠 AI Review Pipeline in Progress...", expanded=True) as status_box:
            st.write("1. Enqueuing task into RabbitMQ `review_queue`...")
            p = st.session_state.problem
            soup = BeautifulSoup(p["description"], "html.parser")
            clean_text = soup.get_text()

            payload = {
                "title": p["title"],
                "description": clean_text,
                "code": st.session_state.get("current_code_payload", ""),
                "topics": p.get("topics", [])
            }

            try:
                res = requests.post(f"{API}/review_code", json=payload, headers=headers, timeout=10)
                if res.status_code != 200:
                    st.error(res.json().get("detail", "Failed to enqueue review task"))
                    st.session_state.review_loading = False
                    st.stop()
                review_id = res.json().get("review_id")
            except Exception as e:
                st.error(f"Cannot connect to backend gateway: {str(e)}")
                st.session_state.review_loading = False
                st.stop()

            # Real-time Server-Sent Events (SSE) with Polling Fallback
            poll_success = False
            
            try:
                # Attempt real-time SSE stream
                stream_url = f"{API}/review_stream/{review_id}"
                with requests.get(stream_url, headers=headers, stream=True, timeout=50) as sse_stream:
                    if sse_stream.status_code == 200:
                        for line in sse_stream.iter_lines():
                            if not line:
                                continue
                            line_str = line.decode("utf-8") if isinstance(line, bytes) else str(line)
                            if line_str.startswith("data:"):
                                data_json_str = line_str[5:].strip()
                                try:
                                    event_payload = json.loads(data_json_str)
                                    msg = event_payload.get("message")
                                    if msg:
                                        st.write(f"• {msg}")
                                    if event_payload.get("status") == "DONE":
                                        st.session_state.last_review = event_payload.get("result", "")
                                        st.session_state.last_review_title = p["title"]
                                        st.session_state.review_loading = False
                                        poll_success = True
                                        status_box.update(label="✅ Review complete (Real-time SSE)!", state="complete", expanded=False)
                                        st.rerun()
                                    elif event_payload.get("status") == "FAILED":
                                        st.error(f"Worker Error: {event_payload.get('error', 'Execution error')}")
                                        st.session_state.review_loading = False
                                        status_box.update(label="❌ Review failed", state="error", expanded=True)
                                        st.stop()
                                except json.JSONDecodeError:
                                    pass
            except Exception:
                # Seamless fallback to polling
                pass

            # Polling with timeout guard as resilience fallback
            if not poll_success:
                st.caption("🔄 Polling status verification...")
                max_wait = 40
                elapsed = 0
                while elapsed < max_wait:
                    time.sleep(1)
                    elapsed += 1
                    try:
                        s_res = requests.get(f"{API}/review_status/{review_id}", timeout=5)
                        if s_res.status_code == 200:
                            s_data = s_res.json()
                            state = s_data.get("status")

                            if state == "DONE":
                                st.session_state.last_review = s_data.get("result", "")
                                st.session_state.last_review_title = p["title"]
                                st.session_state.review_loading = False
                                poll_success = True
                                status_box.update(label="✅ Review complete!", state="complete", expanded=False)
                                st.rerun()
                            elif state == "FAILED":
                                st.error(f"Worker Error: {s_data.get('error', 'Execution error')}")
                                st.session_state.review_loading = False
                                status_box.update(label="❌ Review failed", state="error", expanded=True)
                                st.stop()
                    except Exception:
                        pass

            if not poll_success:
                st.error("Task timed out after 45 seconds. The worker pool may be experiencing heavy load.")
                st.session_state.review_loading = False
                st.rerun()

    # RENDER STRUCTURED REVIEW OUTPUT
    if st.session_state.last_review:
        st.divider()
        rev_title = st.session_state.last_review_title or "Submission Review"
        st.markdown(f"### 📋 AI Review Critique: {rev_title}")

        review_raw = st.session_state.last_review

        if "NO_MISTAKE" in review_raw or "optimal" in review_raw.lower():
            st.success("🎉 **Outstanding!** Your solution is already optimal and adheres strictly to optimal time and space complexity standards.")
        else:
            m, p, c, r, code_fix = parse_review(review_raw)

            c_rev1, c_rev2 = st.columns([1.1, 1])

            with c_rev1:
                st.markdown(f"""
                <div class="card-mistake">
                    <strong style="color: #ef4444; font-size: 0.95rem;">❌ DIAGNOSED MISTAKE / ANTI-PATTERN</strong><br/>
                    <span style="color: #f8fafc; font-size: 0.95rem;">{m or 'Suboptimal complexity or missing edge cases detected.'}</span>
                </div>
                """, unsafe_allow_html=True)

                st.markdown(f"""
                <div class="card-complexity">
                    <strong style="color: #f59e0b; font-size: 0.95rem;">⏱️ COMPLEXITY ANALYSIS</strong><br/>
                    <span style="color: #f8fafc; font-size: 0.95rem;">{c or 'Review expected vs used complexity.'}</span>
                </div>
                """, unsafe_allow_html=True)

                st.markdown(f"""
                <div class="card-reminder">
                    <strong style="color: #10b981; font-size: 0.95rem;">💡 MENTAL TRIGGER & INVARIANT REMINDER</strong><br/>
                    <span style="color: #f8fafc; font-size: 0.95rem;">{r or 'Anchor to the parent algorithmic invariant.'}</span>
                </div>
                """, unsafe_allow_html=True)

                if p:
                    st.markdown(f"**Canonical Pattern:** <span class='badge-pattern'>{p}</span>", unsafe_allow_html=True)

            with c_rev2:
                st.markdown("**💻 Optimal Reference Implementation:**")
                clean_ref = code_fix.strip()
                if clean_ref.startswith("```"):
                    lines = clean_ref.splitlines()
                    clean_ref = "\n".join(lines[1:-1]) if len(lines) > 2 else clean_ref.replace("```", "")
                st.code(clean_ref, language="python" if lang == "python" else None)


# =========================================================================
# TAB 2: SPACED REVISION QUEUE & REDO PROBLEMS
# =========================================================================
with tab_revisions:
    c_due, c_redo = st.columns([1, 1])

    with c_due:
        st.subheader("📅 Patterns Scheduled for Revision")
        st.caption("Exponential spaced repetition intervals (1d → 3d → 7d → 14d → 30d)")
        
        if not user_rev:
            st.info("🎉 No revisions due today! You're completely caught up on scheduled reviews.")
        else:
            for item in user_rev:
                with st.container(border=True):
                    col_p1, col_p2 = st.columns([2, 1])
                    with col_p1:
                        st.markdown(f"**{item.get('pattern', 'Algorithmic Pattern')}**")
                        st.markdown(f"<span class='badge-pattern'>Mastery Level {item.get('level', 1)}</span>", unsafe_allow_html=True)
                    with col_p2:
                        raw_date = item.get("next_revision")
                        clean_date = pd.to_datetime(raw_date).strftime("%b %d, %I:%M %p") if raw_date else "Due Now"
                        st.caption(f"🗓️ {clean_date}")

    with c_redo:
        st.subheader("🔁 Redo Problem Queue")
        st.caption("Problems where anti-patterns were previously identified")
        
        if not user_redo:
            st.success("✨ Your redo list is empty! Excellent problem-solving discipline.")
        else:
            for r_item in user_redo:
                with st.container(border=True):
                    st.markdown(f"**{r_item.get('title', 'Problem')}**")
                    st.markdown(f"<span class='badge-pattern'>{r_item.get('pattern', 'Pattern')}</span>", unsafe_allow_html=True)
                    st.markdown(f"<p style='color: #94a3b8; font-size: 0.85rem; margin-top: 6px;'>{r_item.get('mistake', '')}</p>", unsafe_allow_html=True)
                    
                    c_act1, c_act2 = st.columns([1.5, 1])
                    with c_act1:
                        p_slug = r_item.get("slug", "")
                        st.link_button("🌐 Open LeetCode", f"https://leetcode.com/problems/{p_slug}/", use_container_width=True)
                    with c_act2:
                        if st.button("Mark Solved", key=f"del_redo_{p_slug}", use_container_width=True):
                            requests.delete(f"{API}/redo-list/{p_slug}", headers=headers)
                            st.rerun()


# =========================================================================
# TAB 3: INTERACTIVE ACTIVE RECALL FLASHCARDS
# =========================================================================
with tab_flashcards:
    st.subheader("🃏 Active Recall Flashcards")
    st.caption("Synthesized automatically from your past mistake records to build rapid mental triggers.")

    if not user_flash:
        st.info("Solve a few problems to auto-generate personalized active recall flashcards.")
    else:
        # Display 2 flashcards per row
        cols = st.columns(2)
        for idx, card in enumerate(user_flash):
            col_target = cols[idx % 2]
            with col_target:
                with st.container(border=True):
                    col_h1, col_h2 = st.columns([2, 1])
                    with col_h1:
                        st.markdown(f"**{card.get('pattern', 'Pattern')}**")
                    with col_h2:
                        cnt = card.get('count', 1)
                        st.markdown(f"<span style='color: #ef4444; font-size: 0.8rem; font-weight: 600;'>Failed {cnt}x</span>", unsafe_allow_html=True)

                    st.markdown(f"**Past Problem:** `{card.get('last_title', 'Problem')}`")
                    st.markdown(f"<div class='card-mistake'><strong>Mistake Made:</strong><br/>{card.get('mistake', '')}</div>", unsafe_allow_html=True)
                    
                    with st.expander("👁️ Reveal Mental Trigger & Solution Invariant"):
                        st.markdown(f"<div class='card-reminder'><strong>Key Reminder:</strong><br/>{card.get('reminder', '')}</div>", unsafe_allow_html=True)
                        st.caption(f"Last practiced: {card.get('last_date', 'Recently')}")


# =========================================================================
# TAB 4: SKILL DECAY & ANALYTICS
# =========================================================================
with tab_analytics:
    st.subheader("📊 Skill Retention & Mistake Frequency Analytics")

    c_g1, c_g2 = st.columns([1.2, 1])

    with c_g1:
        st.markdown("#### Mistake Frequency by Algorithmic Pattern")
        mh_data = safe_get("/mistake-history", headers)
        if mh_data:
            df_hist = pd.DataFrame(mh_data)
            fig_hist = px.bar(
                df_hist,
                x="pattern",
                y="count",
                color="count",
                color_continuous_scale="Viridis",
                labels={"pattern": "DSA Pattern", "count": "Mistakes Detected"}
            )
            fig_hist.update_layout(
                paper_bgcolor="rgba(0,0,0,0)",
                plot_bgcolor="rgba(0,0,0,0)",
                font=dict(color="#94a3b8"),
                height=340,
                margin=dict(l=20, r=20, t=20, b=40)
            )
            st.plotly_chart(fig_hist, use_container_width=True)
        else:
            st.info("No mistake records logged yet.")

    with c_g2:
        st.markdown("#### Topic Practice Decay Status")
        if user_heatmap:
            df_heat = pd.DataFrame(user_heatmap)
            status_counts = df_heat["status"].value_counts().reset_index()
            status_counts.columns = ["Status", "Count"]

            fig_donut = px.pie(
                status_counts,
                names="Status",
                values="Count",
                hole=0.6,
                color="Status",
                color_discrete_map={
                    "Fresh": "#10b981",
                    "Revise Soon": "#f59e0b",
                    "Forgotten": "#ef4444"
                }
            )
            fig_donut.update_layout(
                paper_bgcolor="rgba(0,0,0,0)",
                plot_bgcolor="rgba(0,0,0,0)",
                font=dict(color="#94a3b8"),
                height=340,
                margin=dict(l=20, r=20, t=20, b=20)
            )
            st.plotly_chart(fig_donut, use_container_width=True)
        else:
            st.info("Practice topics to populate the retention decay donut.")

    st.divider()

    st.markdown("#### Detailed Topic Decay Table")
    if user_heatmap:
        cols_heat = st.columns(4)
        for i, item in enumerate(user_heatmap):
            c_target = cols_heat[i % 4]
            status_cls = "status-fresh" if item["status"] == "Fresh" else ("status-revise" if item["status"] == "Revise Soon" else "status-forgotten")
            with c_target:
                with st.container(border=True):
                    st.markdown(f"**{item['topic']}**")
                    st.markdown(f"<span class='{status_cls}'>{item['status']}</span>", unsafe_allow_html=True)
                    st.caption(f"Last practiced: {item['days_since_practice']}d ago")

    st.write("")
    st.markdown("#### Pattern Mastery & Severity Breakdown")
    pstats = safe_get("/pattern-stats", headers)
    if pstats:
        df_p = pd.DataFrame(pstats)
        if "last_date" in df_p.columns:
            df_p["last_date"] = pd.to_datetime(df_p["last_date"]).dt.strftime("%Y-%m-%d")
        st.dataframe(
            df_p[["pattern", "count", "status", "last_date"]],
            column_config={
                "pattern": "Algorithmic Pattern",
                "count": "Total Mistakes",
                "status": "Risk Level",
                "last_date": "Last Attempt"
            },
            use_container_width=True,
            hide_index=True
        )

    st.divider()
    st.markdown("#### 🔬 RAG Retrieval Benchmark & Semantic Groundedness")
    st.caption("Benchmark the 933KB FAISS algorithmic invariants index against canonical DSA problem archetypes.")
    
    if st.button("⚡ Run Live RAG Evaluation Benchmark", use_container_width=True):
        with st.spinner("Evaluating vector retrieval across canonical DSA patterns..."):
            try:
                rag_report = safe_get("/rag/evaluate?top_k=4", headers)
                if rag_report and "recall_at_1_pct" in rag_report:
                    st.session_state["rag_report"] = rag_report
                    st.success("✅ RAG Benchmark evaluation completed successfully!")
                else:
                    st.warning("Could not fetch RAG report. Ensure backend gateway is running.")
            except Exception as e:
                st.error(f"RAG evaluation request failed: {e}")

    if "rag_report" in st.session_state:
        rep = st.session_state["rag_report"]
        rc1, rc2, rc3, rc4 = st.columns(4)
        rc1.metric("Precision @ 1", f"{rep.get('recall_at_1_pct')}%")
        rc2.metric("Recall @ 4", f"{rep.get('recall_at_k_pct')}%")
        rc3.metric("MRR Score", f"{rep.get('mean_reciprocal_rank')}")
        rc4.metric("FAISS Latency", f"{rep.get('average_cold_latency_ms')} ms")
        
        if "detailed_results" in rep:
            df_rag = pd.DataFrame(rep["detailed_results"])
            st.dataframe(
                df_rag[["title", "expected_pattern", "found_rank", "hit_at_1", "invariant_coverage", "cold_latency_ms"]],
                column_config={
                    "title": "Benchmark Problem",
                    "expected_pattern": "Canonical Pattern Target",
                    "found_rank": "Retrieval Rank (1-4)",
                    "hit_at_1": "Top-1 Hit",
                    "invariant_coverage": "Invariant %",
                    "cold_latency_ms": "Search Latency (ms)"
                },
                use_container_width=True,
                hide_index=True
            )
