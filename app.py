
# ============================================================
# NEXORA AI V11 - PREMIUM UI EDITION APPLICATION
# Gemini AI + Firebase Authentication + Firestore + Gradio
# ============================================================

import gradio as gr
import requests
import json
import tempfile
import os
from datetime import datetime, timezone
from firebase_admin import auth
from google.cloud.firestore_v1.base_query import FieldFilter

# ------------------------------------------------------------
# 1. HOSTING CONFIGURATION (RENDER)
# ------------------------------------------------------------

import firebase_admin
from firebase_admin import credentials, firestore

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
FIREBASE_API_KEY = os.environ.get("FIREBASE_API_KEY", "").strip()

if not GEMINI_API_KEY or not FIREBASE_API_KEY:
    raise RuntimeError(
        "Missing GEMINI_API_KEY or FIREBASE_API_KEY environment variable. "
        "Add both in the Render Environment settings."
    )

# Firebase service account must be supplied as a Render secret file path
# (GOOGLE_APPLICATION_CREDENTIALS) or as JSON in an environment variable.
if not firebase_admin._apps:
    service_account_path = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS", "").strip()
    service_account_json = os.environ.get("FIREBASE_SERVICE_ACCOUNT_JSON", "").strip()

    if service_account_path:
        firebase_credential = credentials.Certificate(service_account_path)
    elif service_account_json:
        try:
            firebase_credential = credentials.Certificate(json.loads(service_account_json))
        except json.JSONDecodeError as exc:
            raise RuntimeError("FIREBASE_SERVICE_ACCOUNT_JSON is not valid JSON.") from exc
    else:
        raise RuntimeError(
            "Firebase service account is missing. Add a Render secret file and set "
            "GOOGLE_APPLICATION_CREDENTIALS, or add FIREBASE_SERVICE_ACCOUNT_JSON."
        )

    firebase_admin.initialize_app(firebase_credential)

db = firestore.client()

# Fail early if Firestore credentials or access are incorrect.
list(db.collection("generated_content").limit(1).stream())

MODEL = "gemini-3.5-flash-lite"

GEMINI_URL = (
    f"https://generativelanguage.googleapis.com/v1beta/"
    f"models/{MODEL}:generateContent"
)

FIREBASE_AUTH_URL = (
    "https://identitytoolkit.googleapis.com/v1/accounts:"
)

COLLECTION = "generated_content"

print("NEXORA AI V11 CONFIGURATION: READY")

# ------------------------------------------------------------
# 2. COMMON HELPERS
# ------------------------------------------------------------

def api_error(response):
    try:
        return response.json().get("error", {}).get(
            "message", "Unknown API error"
        )
    except Exception:
        return response.text[:400]


def verify_session(session):
    if not session or not session.get("id_token"):
        raise ValueError("Please login first.")

    decoded = auth.verify_id_token(session["id_token"])

    if decoded["uid"] != session.get("uid"):
        raise ValueError("Invalid user session.")

    return decoded["uid"]


def get_user_collection(session):
    uid = verify_session(session)

    return (
        db.collection(COLLECTION)
        .where(filter=FieldFilter("user_id", "==", uid))
    )


def call_gemini(prompt):
    response = requests.post(
        GEMINI_URL,
        params={"key": GEMINI_API_KEY},
        json={
            "contents": [
                {"parts": [{"text": prompt}]}
            ],
            "generationConfig": {
                "temperature": 0.7,
                "maxOutputTokens": 1400
            }
        },
        timeout=60
    )

    if not response.ok:
        raise ValueError("Gemini API: " + api_error(response))

    data = response.json()
    candidates = data.get("candidates", [])

    if not candidates:
        raise ValueError("Gemini did not return any content.")

    parts = candidates[0].get("content", {}).get("parts", [])
    result = "\n".join(
        part["text"] for part in parts if "text" in part
    )

    if not result.strip():
        raise ValueError("Gemini returned an empty response.")

    return result


def save_generated_content(session, content, tool_type, prompt):
    uid = verify_session(session)

    doc_ref = db.collection(COLLECTION).document()

    doc_ref.set({
        "user_id": uid,
        "email": session.get("email", ""),
        "content": content,
        "tool_type": tool_type,
        "prompt": prompt,
        "created_at": datetime.now(timezone.utc)
    })

    return doc_ref.id


def create_download(content):
    temp = tempfile.NamedTemporaryFile(
        mode="w",
        suffix=".txt",
        prefix="nexora_",
        encoding="utf-8",
        delete=False
    )
    temp.write(content)
    temp.close()
    return temp.name


# ------------------------------------------------------------
# 3. FIREBASE SIGNUP
# ------------------------------------------------------------

def signup_user(email, password):
    email = (email or "").strip()

    if not email or not password:
        return None, "Enter email and password.", gr.update(), gr.update()

    if len(password) < 6:
        return None, "Password must be at least 6 characters.", gr.update(), gr.update()

    try:
        response = requests.post(
            FIREBASE_AUTH_URL + "signUp",
            params={"key": FIREBASE_API_KEY},
            json={
                "email": email,
                "password": password,
                "returnSecureToken": True
            },
            timeout=30
        )

        if not response.ok:
            raise ValueError(api_error(response))

        data = response.json()
        token = data["idToken"]
        decoded = auth.verify_id_token(token)

        session = {
            "id_token": token,
            "uid": decoded["uid"],
            "email": email
        }

        return (
            session,
            "Account created successfully!",
            gr.update(visible=False),
            gr.update(visible=True)
        )

    except Exception as e:
        return None, "Signup failed: " + str(e), gr.update(), gr.update()


# ------------------------------------------------------------
# 4. FIREBASE LOGIN
# ------------------------------------------------------------

def login_user(email, password):
    email = (email or "").strip()

    if not email or not password:
        return None, "Enter email and password.", gr.update(), gr.update()

    try:
        response = requests.post(
            FIREBASE_AUTH_URL + "signInWithPassword",
            params={"key": FIREBASE_API_KEY},
            json={
                "email": email,
                "password": password,
                "returnSecureToken": True
            },
            timeout=30
        )

        if not response.ok:
            raise ValueError(api_error(response))

        data = response.json()
        decoded = auth.verify_id_token(data["idToken"])

        session = {
            "id_token": data["idToken"],
            "uid": decoded["uid"],
            "email": email
        }

        return (
            session,
            "Login successful!",
            gr.update(visible=False),
            gr.update(visible=True)
        )

    except Exception as e:
        return None, "Login failed: " + str(e), gr.update(), gr.update()


# ------------------------------------------------------------
# 5. LOGOUT
# ------------------------------------------------------------

def logout_user():
    return (
        None,
        "Logged out successfully.",
        gr.update(visible=True),
        gr.update(visible=False)
    )


# ------------------------------------------------------------
# 6. COMMON AI TOOL ENGINE
# ------------------------------------------------------------

def run_ai_tool(session, prompt, tool_type):
    try:
        verify_session(session)

        if not prompt or not prompt.strip():
            return "", None, "Please enter the required information."

        content = call_gemini(prompt)

        save_generated_content(
            session,
            content,
            tool_type,
            prompt
        )

        download_file = create_download(content)

        return (
            content,
            download_file,
            "Generated and saved successfully!"
        )

    except Exception as e:
        return "", None, "Error: " + str(e)


# ------------------------------------------------------------
# 7. CONTENT GENERATOR
# ------------------------------------------------------------

def content_generator(session, business, language, platform, tone, offer):

    if not all([
        business, language, platform, tone, offer
    ]):
        return "", None, "Please fill in all fields."

    prompt = f"""
You are Nexora AI, a professional Indian regional content assistant.

Create original marketing content.

Business: {business}
Language: {language}
Platform: {platform}
Tone: {tone}
Product or offer: {offer}

Include:
1. Attractive headline
2. Engaging caption
3. Relevant hashtags
4. Clear call to action

Use natural, simple language.
Do not invent product facts, discounts or unsupported claims.
"""

    return run_ai_tool(session, prompt, "content_generator")


# ------------------------------------------------------------
# 8. CAPTION VARIATIONS
# ------------------------------------------------------------

def caption_variations(session, caption, language):
    prompt = f"""
Create five different engaging versions of this caption.
Language: {language}
Original caption: {caption}
Keep the meaning accurate and make every version distinct.
"""
    return run_ai_tool(session, prompt, "caption_variations")


# ------------------------------------------------------------
# 9. HASHTAG GENERATOR
# ------------------------------------------------------------

def hashtag_generator(session, topic, language, platform):
    prompt = f"""
Generate relevant social media hashtags.
Topic: {topic}
Language: {language}
Platform: {platform}

Provide a useful mixture of relevant, regional and niche hashtags.
Avoid irrelevant or misleading tags.
"""
    return run_ai_tool(session, prompt, "hashtag_generator")


# ------------------------------------------------------------
# 10. CONTENT REWRITER
# ------------------------------------------------------------

def content_rewriter(session, original, language, tone):
    prompt = f"""
Rewrite the following content in {language}.
Desired tone: {tone}

Improve clarity, grammar and engagement.
Preserve the original meaning and factual details.

Content:
{original}
"""
    return run_ai_tool(session, prompt, "content_rewriter")


# ------------------------------------------------------------
# 11. FESTIVAL CONTENT
# ------------------------------------------------------------

def festival_content(session, festival, business, language):
    prompt = f"""
Create suitable festival marketing content.
Festival: {festival}
Business: {business}
Language: {language}

Include a headline, caption, hashtags and call to action.
Be respectful of the festival and avoid inventing offers.
"""
    return run_ai_tool(session, prompt, "festival_content")


# ------------------------------------------------------------
# 12. BRAND VOICE ASSISTANT
# ------------------------------------------------------------

def brand_voice(session, business, voice, audience, language):
    prompt = f"""
Create social media content using the specified brand voice.

Business: {business}
Brand voice: {voice}
Target audience: {audience}
Language: {language}

Create a headline, caption, hashtags and call to action.
Keep the voice consistent and natural.
"""
    return run_ai_tool(session, prompt, "brand_voice")


# ------------------------------------------------------------
# 13. CONTENT HISTORY
# ------------------------------------------------------------

def load_history(session):
    try:
        docs = list(
            get_user_collection(session)
            .order_by("created_at", direction="DESCENDING")
            .limit(30)
            .stream()
        )

        history = []

        for doc in docs:
            item = doc.to_dict()

            created = item.get("created_at")
            history.append({
                "document_id": doc.id,
                "tool": item.get("tool_type", ""),
                "content": item.get("content", ""),
                "created_at": str(created or "")
            })

        if not history:
            return []

        return history

    except Exception as e:
        return [{"error": str(e)}]


# ------------------------------------------------------------
# 14. DELETE CONTENT
# ------------------------------------------------------------

def delete_content(session, document_id):
    try:
        uid = verify_session(session)

        document_id = (document_id or "").strip()

        if not document_id:
            return "Enter a document ID.", load_history(session)

        ref = db.collection(COLLECTION).document(document_id)
        doc = ref.get()

        if not doc.exists:
            return "Document not found.", load_history(session)

        if doc.to_dict().get("user_id") != uid:
            return "Permission denied.", load_history(session)

        ref.delete()

        return "Content deleted successfully!", load_history(session)

    except Exception as e:
        return "Delete error: " + str(e), []


# ------------------------------------------------------------
# 15. ANALYTICS DASHBOARD
# ------------------------------------------------------------

def get_analytics(session):
    try:
        docs = list(get_user_collection(session).stream())

        total = len(docs)
        usage = {}

        for doc in docs:
            tool = doc.to_dict().get("tool_type", "other")
            usage[tool] = usage.get(tool, 0) + 1

        return {
            "total_generated_content": total,
            "tool_usage": usage,
            "most_used_tool": (
                max(usage, key=usage.get) if usage else "No activity yet"
            ),
            "message": "Statistics are based on your saved content."
        }

    except Exception as e:
        return {"error": str(e)}


# ============================================================
# 16. COMPLETE GRADIO APPLICATION
# ============================================================

NEXORA_V11_CSS = r"""
:root {
  --nx-ink: #172033;
  --nx-muted: #68758b;
  --nx-primary: #5146e5;
  --nx-border: #e7eaf2;
  --nx-surface: #ffffff;
}
.gradio-container {
  max-width: 1180px !important;
  margin: 0 auto !important;
  background: #f6f7fb !important;
  color: var(--nx-ink) !important;
  font-family: Inter, ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif !important;
}
.gradio-container > .main { padding: 24px 22px 42px !important; }
.nx-brandbar {
  display:flex; align-items:center; justify-content:space-between; gap:16px;
  padding:18px 22px; margin:4px 0 24px; border:1px solid var(--nx-border);
  border-radius:18px; background:rgba(255,255,255,.94);
  box-shadow:0 8px 28px rgba(26,36,65,.045);
}
.nx-brand { display:flex; align-items:center; gap:12px; }
.nx-mark {
  width:42px; height:42px; display:grid; place-items:center; border-radius:13px;
  color:white; font-weight:800; font-size:18px;
  background:linear-gradient(135deg,#5146e5,#8277ff);
  box-shadow:0 6px 16px rgba(81,70,229,.22);
}
.nx-brandname { font-size:19px; font-weight:800; letter-spacing:-.5px; color:#172033; }
.nx-tagline { color:#778198; font-size:11px; margin-top:2px; letter-spacing:1.4px; text-transform:uppercase; }
.nx-pill { border:1px solid #e6e8f4; background:#f7f7ff; color:#5146e5; padding:7px 11px; border-radius:999px; font-size:11px; font-weight:700; }
.nx-hero { padding:27px 28px; margin-bottom:20px; border-radius:20px; color:white;
  background:radial-gradient(circle at 85% 15%,rgba(255,255,255,.2),transparent 28%),linear-gradient(115deg,#202b49,#343b70 58%,#5146e5);
  box-shadow:0 14px 34px rgba(37,43,89,.14); }
.nx-hero h1 { color:white !important; font-size:clamp(25px,4vw,36px) !important; line-height:1.15 !important; margin:0 0 9px !important; letter-spacing:-1.1px; }
.nx-hero p { color:#e4e7ff !important; margin:0 !important; font-size:14px; max-width:660px; line-height:1.65; }
.nx-eyebrow { color:#c9c7ff; text-transform:uppercase; letter-spacing:1.8px; font-size:10px; font-weight:800; margin-bottom:10px; }
.gradio-container .tabs { border:1px solid var(--nx-border) !important; border-radius:17px !important; padding:8px !important; background:#fff !important; box-shadow:0 8px 25px rgba(26,36,65,.035); }
.gradio-container button[role="tab"] { border-radius:10px !important; font-weight:650 !important; }
.gradio-container button[role="tab"][aria-selected="true"] { background:#efefff !important; color:#4338ca !important; }
.gradio-container .block, .gradio-container .form { border-color:var(--nx-border) !important; }
.gradio-container input, .gradio-container textarea, .gradio-container [role="listbox"] { border-radius:10px !important; }
.gradio-container textarea:focus, .gradio-container input:focus { border-color:#8c85f5 !important; box-shadow:0 0 0 3px rgba(81,70,229,.09) !important; }
.gradio-container button.primary { background:linear-gradient(135deg,#5146e5,#6c63f0) !important; border:0 !important; border-radius:10px !important; font-weight:700 !important; box-shadow:0 5px 13px rgba(81,70,229,.18); }
.gradio-container button.secondary { border-radius:10px !important; font-weight:650 !important; }
.nx-section-note { color:#778198; font-size:13px; line-height:1.6; margin-top:-5px; }
.nx-footer { text-align:center; color:#8790a3; font-size:11px; padding:22px 8px 4px; letter-spacing:.2px; }
@media(max-width:640px) {
 .gradio-container > .main { padding:12px 10px 28px !important; }
 .nx-brandbar { padding:14px; margin-bottom:14px; }
 .nx-hero { padding:21px 18px; border-radius:16px; }
 .nx-pill { display:none; }
}
"""

with gr.Blocks(
    title="Nexora AI | Create. Automate. Grow."
) as app:

    session_state = gr.State(None)

    # BRAND HEADER
    gr.HTML("""
    <div class="nx-brandbar">
      <div class="nx-brand">
        <div class="nx-mark">N</div>
        <div><div class="nx-brandname">NEXORA AI</div>
        <div class="nx-tagline">Create. Automate. Grow.</div></div>
      </div>
      <div class="nx-pill">REGIONAL AI CONTENT STUDIO</div>
    </div>
    <div class="nx-hero">
      <div class="nx-eyebrow">Your creative workspace</div>
      <h1>Good ideas deserve<br>great content.</h1>
      <p>Create, refine and organize marketing content for your business in Marathi, Hindi and English — all in one focused workspace.</p>
    </div>
    """)

    # --------------------------------------------------------
    # LOGIN PANEL
    # --------------------------------------------------------

    with gr.Column(visible=True) as login_panel:

        gr.Markdown("## Welcome back")
        gr.Markdown('<div class="nx-section-note">Sign in to continue to your content workspace, or create an account to get started.</div>')

        email_input = gr.Textbox(
            label="Email",
            placeholder="Enter your email"
        )

        password_input = gr.Textbox(
            label="Password",
            type="password"
        )

        with gr.Row():
            signup_btn = gr.Button(
                "Create Account",
                variant="primary"
            )
            login_btn = gr.Button("Login")

        auth_status = gr.Textbox(
            label="Account Status",
            interactive=False
        )

    # --------------------------------------------------------
    # MAIN DASHBOARD
    # --------------------------------------------------------

    with gr.Column(visible=False) as dashboard:

        gr.Markdown("""
        ## Your workspace
        <div class="nx-section-note">Choose a tool below to create content, keep your ideas organized and understand your activity.</div>
        """)

        with gr.Tabs():

            # CONTENT GENERATOR
            with gr.Tab("✨ Content Generator"):

                business_input = gr.Textbox(
                    label="Business Type",
                    placeholder="Restaurant, Fashion, Coaching..."
                )

                language_input = gr.Dropdown(
                    ["Marathi", "Hindi", "English"],
                    value="Marathi",
                    label="Language"
                )

                platform_input = gr.Dropdown(
                    ["Instagram", "Facebook", "WhatsApp", "LinkedIn"],
                    value="Instagram",
                    label="Platform"
                )

                tone_input = gr.Dropdown(
                    ["Professional", "Friendly", "Creative", "Formal"],
                    value="Friendly",
                    label="Tone"
                )

                offer_input = gr.Textbox(
                    label="Product or Offer",
                    placeholder="Describe your product or service"
                )

                generate_btn = gr.Button(
                    "Generate AI Content",
                    variant="primary"
                )

                generated_output = gr.Textbox(
                    label="Generated Content",
                    lines=12
                )

                generated_file = gr.File(label="Download Content")

                generation_status = gr.Textbox(
                    label="Status",
                    interactive=False
                )

                generate_btn.click(
                    content_generator,
                    inputs=[
                        session_state,
                        business_input,
                        language_input,
                        platform_input,
                        tone_input,
                        offer_input
                    ],
                    outputs=[
                        generated_output,
                        generated_file,
                        generation_status
                    ]
                )

            # CAPTION VARIATIONS
            with gr.Tab("📝 Caption Variations"):

                caption_input = gr.Textbox(
                    label="Original Caption",
                    lines=5
                )

                caption_language = gr.Dropdown(
                    ["Marathi", "Hindi", "English"],
                    value="Marathi",
                    label="Language"
                )

                caption_btn = gr.Button("Generate Variations")

                caption_output = gr.Textbox(
                    label="Caption Variations",
                    lines=12
                )

                caption_file = gr.File(label="Download")

                caption_status = gr.Textbox(
                    label="Status"
                )

                caption_btn.click(
                    caption_variations,
                    inputs=[
                        session_state,
                        caption_input,
                        caption_language
                    ],
                    outputs=[
                        caption_output,
                        caption_file,
                        caption_status
                    ]
                )

            # HASHTAG GENERATOR
            with gr.Tab("#️⃣ Hashtag Generator"):

                hashtag_topic = gr.Textbox(
                    label="Business or Post Topic"
                )

                hashtag_language = gr.Dropdown(
                    ["Marathi", "Hindi", "English"],
                    value="Marathi",
                    label="Language"
                )

                hashtag_platform = gr.Dropdown(
                    ["Instagram", "Facebook", "LinkedIn"],
                    value="Instagram",
                    label="Platform"
                )

                hashtag_btn = gr.Button("Generate Hashtags")

                hashtag_output = gr.Textbox(
                    label="Generated Hashtags",
                    lines=8
                )

                hashtag_file = gr.File(label="Download")

                hashtag_status = gr.Textbox(label="Status")

                hashtag_btn.click(
                    hashtag_generator,
                    inputs=[
                        session_state,
                        hashtag_topic,
                        hashtag_language,
                        hashtag_platform
                    ],
                    outputs=[
                        hashtag_output,
                        hashtag_file,
                        hashtag_status
                    ]
                )

            # CONTENT REWRITER
            with gr.Tab("✍️ Content Rewriter"):

                rewrite_input = gr.Textbox(
                    label="Original Content",
                    lines=7
                )

                rewrite_language = gr.Dropdown(
                    ["Marathi", "Hindi", "English"],
                    value="Marathi",
                    label="Language"
                )

                rewrite_tone = gr.Dropdown(
                    ["Professional", "Friendly", "Creative", "Formal"],
                    value="Professional",
                    label="Tone"
                )

                rewrite_btn = gr.Button("Rewrite Content")

                rewrite_output = gr.Textbox(
                    label="Rewritten Content",
                    lines=10
                )

                rewrite_file = gr.File(label="Download")

                rewrite_status = gr.Textbox(label="Status")

                rewrite_btn.click(
                    content_rewriter,
                    inputs=[
                        session_state,
                        rewrite_input,
                        rewrite_language,
                        rewrite_tone
                    ],
                    outputs=[
                        rewrite_output,
                        rewrite_file,
                        rewrite_status
                    ]
                )

            # FESTIVAL CONTENT
            with gr.Tab("🎉 Festival Content"):

                festival_input = gr.Textbox(
                    label="Festival Name"
                )

                festival_business = gr.Textbox(
                    label="Business Type"
                )

                festival_language = gr.Dropdown(
                    ["Marathi", "Hindi", "English"],
                    value="Marathi",
                    label="Language"
                )

                festival_btn = gr.Button("Generate Festival Content")

                festival_output = gr.Textbox(
                    label="Festival Content",
                    lines=10
                )

                festival_file = gr.File(label="Download")

                festival_status = gr.Textbox(label="Status")

                festival_btn.click(
                    festival_content,
                    inputs=[
                        session_state,
                        festival_input,
                        festival_business,
                        festival_language
                    ],
                    outputs=[
                        festival_output,
                        festival_file,
                        festival_status
                    ]
                )

            # BRAND VOICE
            with gr.Tab("🎯 Brand Voice"):

                brand_business = gr.Textbox(
                    label="Business Type"
                )

                brand_voice_input = gr.Dropdown(
                    ["Professional", "Friendly", "Premium",
                     "Creative", "Traditional", "Modern"],
                    value="Professional",
                    label="Brand Voice"
                )

                brand_audience = gr.Textbox(
                    label="Target Audience"
                )

                brand_language = gr.Dropdown(
                    ["Marathi", "Hindi", "English"],
                    value="Marathi",
                    label="Language"
                )

                brand_btn = gr.Button("Generate Brand Content")

                brand_output = gr.Textbox(
                    label="Brand Content",
                    lines=10
                )

                brand_file = gr.File(label="Download")

                brand_status = gr.Textbox(label="Status")

                brand_btn.click(
                    brand_voice,
                    inputs=[
                        session_state,
                        brand_business,
                        brand_voice_input,
                        brand_audience,
                        brand_language
                    ],
                    outputs=[
                        brand_output,
                        brand_file,
                        brand_status
                    ]
                )

            # CONTENT HISTORY
            with gr.Tab("📚 Content History"):

                refresh_history_btn = gr.Button("Refresh History")

                history_output = gr.JSON(
                    label="Your Saved Content"
                )

                refresh_history_btn.click(
                    load_history,
                    inputs=session_state,
                    outputs=history_output
                )

                delete_id_input = gr.Textbox(
                    label="Document ID to Delete"
                )

                delete_btn = gr.Button(
                    "Delete Selected Content",
                    variant="stop"
                )

                delete_status = gr.Textbox(
                    label="Delete Status"
                )

                delete_btn.click(
                    delete_content,
                    inputs=[
                        session_state,
                        delete_id_input
                    ],
                    outputs=[
                        delete_status,
                        history_output
                    ]
                )

            # ANALYTICS
            with gr.Tab("📊 Analytics"):

                gr.Markdown("## Your Content Analytics")

                analytics_btn = gr.Button("Refresh Analytics")

                analytics_output = gr.JSON(
                    label="Usage Statistics"
                )

                analytics_btn.click(
                    get_analytics,
                    inputs=session_state,
                    outputs=analytics_output
                )

            # ACCOUNT
            with gr.Tab("⚙️ Account"):

                gr.Markdown("""
                ## Account Management
                Your Nexora AI account session.
                """)

                logout_btn = gr.Button(
                    "Logout",
                    variant="stop"
                )

                logout_status = gr.Textbox(
                    label="Account Status"
                )

    # --------------------------------------------------------
    # AUTHENTICATION EVENTS
    # --------------------------------------------------------

    signup_btn.click(
        signup_user,
        inputs=[email_input, password_input],
        outputs=[
            session_state,
            auth_status,
            login_panel,
            dashboard
        ]
    )

    login_btn.click(
        login_user,
        inputs=[email_input, password_input],
        outputs=[
            session_state,
            auth_status,
            login_panel,
            dashboard
        ]
    )

    logout_btn.click(
        logout_user,
        inputs=[],
        outputs=[
            session_state,
            logout_status,
            login_panel,
            dashboard
        ]
    )

    gr.HTML("""
    <div class="nx-footer">NEXORA AI · CREATE. AUTOMATE. GROW. · MADE FOR BUSINESSES ACROSS INDIA</div>
    """)


# ------------------------------------------------------------
# 17. APPLICATION READY
# ------------------------------------------------------------

print("==========================================")
print("NEXORA AI V11 - PREMIUM UI EDITION")
print("==========================================")
print("Firebase Authentication: READY")
print("Gemini AI Engine: READY")
print("Content Generator: READY")
print("Caption Variations: READY")
print("Hashtag Generator: READY")
print("Content Rewriter: READY")
print("Festival Content: READY")
print("Brand Voice Assistant: READY")
print("Content History: READY")
print("Delete Content: READY")
print("Analytics: READY")
print("Image Generation: NOT INCLUDED")
print("==========================================")

if __name__ == "__main__":
    app.launch(
        server_name="0.0.0.0",
        server_port=int(os.environ.get("PORT", "7860")),
        share=False,
        theme=gr.themes.Soft(primary_hue="indigo", secondary_hue="slate", neutral_hue="slate"),
        css=NEXORA_V11_CSS,
        debug=False
    )