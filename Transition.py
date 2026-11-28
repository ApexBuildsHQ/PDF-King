import os
import re
import json
import time
import base64
import requests
import torch
from google.colab import userdata
from transformers import AutoTokenizer, AutoModelForCausalLM, BitsAndBytesConfig

USE_GOOGLE_DRIVE = False

INPUT_JSON_PATH = "ar/tools.json"
OUTPUT_FILE_NAME = "faq.json"
LOCAL_SAVE_DIR = "/content/translated_locales"

GITHUB_TOKEN = userdata.get("GITHUB_TOKEN")
GITHUB_OWNER = "ApexBuildsHQ"
GITHUB_REPO = "PDF-King"
GITHUB_BRANCH = "Control"
GITHUB_BASE_PATH = "src/locales"

BATCH_SIZE = 6
BATCH_INDEX = 0

MODEL_ID = "Qwen/Qwen2.5-7B-Instruct"

ALL_TARGET_LANGUAGES = [
    ("es", "Spanish"),
    ("fr", "French"),
    ("de", "German"),
    ("zh", "Chinese (Simplified)"),
    ("zh-TW", "Chinese (Traditional)"),
    ("hi", "Hindi"),
    ("ja", "Japanese"),
    ("pt", "Portuguese"),
    ("ru", "Russian"),
    ("it", "Italian"),
    ("ko", "Korean"),
    ("tr", "Turkish"),
    ("nl", "Dutch"),
    ("pl", "Polish"),
    ("vi", "Vietnamese"),
    ("th", "Thai"),
    ("id", "Indonesian"),
    ("fa", "Persian"),
    ("ur", "Urdu"),
    ("he", "Hebrew"),
    ("sv", "Swedish"),
    ("no", "Norwegian"),
    ("da", "Danish"),
    ("fi", "Finnish"),
    ("el", "Greek"),
    ("cs", "Czech"),
    ("ro", "Romanian"),
    ("hu", "Hungarian"),
    ("uk", "Ukrainian"),
    ("bn", "Bengali"),
    ("ms", "Malay"),
    ("tl", "Filipino / Tagalog"),
    ("sk", "Slovak"),
    ("bg", "Bulgarian"),
    ("hr", "Croatian"),
    ("sr", "Serbian"),
    ("lt", "Lithuanian"),
    ("sl", "Slovenian"),
    ("et", "Estonian"),
    ("lv", "Latvian"),
    ("sq", "Albanian"),
    ("kk", "Kazakh"),
    ("uz", "Uzbek"),
    ("az", "Azerbaijani"),
    ("ka", "Georgian"),
    ("ta", "Tamil"),
    ("te", "Telugu"),
    ("mr", "Marathi"),
]

SKIP_EXACT_VALUES = {"Calculator King", "PDF King", "A4", "US Letter", "1, 2, 3", "1 / N", "Page 1 of N"}

if USE_GOOGLE_DRIVE:
    from google.colab import drive
    drive.mount("/content/drive")

assert torch.cuda.is_available(), "لم يتم العثور على GPU! فعّل T4 GPU من Runtime > Change runtime type."

bnb_config = BitsAndBytesConfig(
    load_in_4bit=True,
    bnb_4bit_quant_type="nf4",
    bnb_4bit_compute_dtype=torch.float16,
    bnb_4bit_use_double_quant=True,
)

print(f"جارٍ تحميل النموذج {MODEL_ID} على GPU...")
tokenizer = AutoTokenizer.from_pretrained(MODEL_ID)
model = AutoModelForCausalLM.from_pretrained(
    MODEL_ID,
    quantization_config=bnb_config,
    device_map="auto",
)
model.eval()
print("تم تحميل النموذج بنجاح!")

PLACEHOLDER_PATTERN = re.compile(r"\{\{[^{}]+\}\}")

def mask_double_braces(text: str):
    placeholders = PLACEHOLDER_PATTERN.findall(text)
    masked_text = text
    for idx, ph in enumerate(placeholders):
        masked_text = masked_text.replace(ph, f"__VAR_{idx}__", 1)
    return masked_text, placeholders

def unmask_double_braces(translated_text: str, placeholders: list) -> str:
    result = translated_text
    for idx, ph in enumerate(placeholders):
        token = f"__VAR_{idx}__"
        if token in result:
            result = result.replace(token, ph)
        else:
            spaced_pattern = re.compile(rf"_\s*_\s*VAR\s*_\s*{idx}\s*_\s*_", re.IGNORECASE)
            result = spaced_pattern.sub(ph, result)
    return result

def has_all_placeholders(original_text: str, final_text: str) -> bool:
    return PLACEHOLDER_PATTERN.findall(original_text) == PLACEHOLDER_PATTERN.findall(final_text)

def translate_string_with_llm(text: str, target_lang_name: str, retries: int = 3) -> str:
    if not text or not text.strip() or text.strip() in SKIP_EXACT_VALUES:
        return text

    masked_text, placeholders = mask_double_braces(text)

    system_prompt = (
        f"You are a professional software and technical SEO translator into {target_lang_name}. "
        "Translate ONLY the given text naturally, accurately, and idiomatically for a web application. "
        "CRITICAL RULES:\n"
        "1. Never translate or modify any placeholder token like __VAR_0__, __VAR_1__, etc.\n"
        "2. Keep technical terms/acronyms (PDF, OCR, DPI, ZIP, XLSX, CSV, JSON, Markdown, RC4-128, XRef, XMP, OLED, WebAssembly, PWA) accurate.\n"
        "3. Output ONLY the translated text with no quotes, markdown fences, or explanations."
    )

    for _ in range(retries):
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": masked_text},
        ]
        prompt_text = tokenizer.apply_chat_template(
            messages, tokenize=False, add_generation_prompt=True
        )
        inputs = tokenizer([prompt_text], return_tensors="pt").to(model.device)

        with torch.no_grad():
            outputs = model.generate(
                **inputs,
                max_new_tokens=512,
                do_sample=False,
                temperature=None,
                top_p=None,
            )

        generated_ids = outputs[0][inputs["input_ids"].shape[1]:]
        raw_translation = tokenizer.decode(generated_ids, skip_special_tokens=True).strip()
        if len(raw_translation) >= 2 and raw_translation[0] == raw_translation[-1] and raw_translation[0] in ('"', "'"):
            raw_translation = raw_translation[1:-1].strip()

        restored_text = unmask_double_braces(raw_translation, placeholders)
        if has_all_placeholders(text, restored_text):
            return restored_text

        time.sleep(0.2)

    print(f"  [تحذير] تعذر التحقق من متغيرات {{...}} في النص، تم الإبقاء على الأصل: {text[:40]}...")
    return text

def translate_json_node(node, target_lang_name: str):
    if isinstance(node, dict):
        return {k: translate_json_node(v, target_lang_name) for k, v in node.items()}
    if isinstance(node, list):
        return [translate_json_node(item, target_lang_name) for item in node]
    if isinstance(node, str):
        return translate_string_with_llm(node, target_lang_name)
    return node

def upload_file_to_github(local_file_path: str, repo_file_path: str, commit_message: str):
    if not (GITHUB_TOKEN and GITHUB_OWNER and GITHUB_REPO):
        print("  [تنبيه] بيانات GitHub غير مكتملة؛ تم الحفظ محلياً داخل Colab فقط.")
        return

    url = f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO}/contents/{repo_file_path}"
    headers = {
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json",
    }

    with open(local_file_path, "rb") as f:
        content_b64 = base64.b64encode(f.read()).decode("utf-8")

    sha = None
    get_resp = requests.get(url, headers=headers, params={"ref": GITHUB_BRANCH}, timeout=30)
    if get_resp.status_code == 200:
        sha = get_resp.json().get("sha")

    payload = {
        "message": commit_message,
        "content": content_b64,
        "branch": GITHUB_BRANCH,
    }
    if sha:
        payload["sha"] = sha

    put_resp = requests.put(url, headers=headers, json=payload, timeout=30)
    if put_resp.status_code in (200, 201):
        print(f"  [GitHub] تم الرفع والحفظ بنجاح: {repo_file_path}")
    else:
        print(f"  [GitHub خطأ] فشل رفع {repo_file_path} ({put_resp.status_code}): {put_resp.text[:200]}")

def run_batch():
    assert INPUT_JSON_PATH and os.path.exists(INPUT_JSON_PATH), "تأكد من صحة مسار INPUT_JSON_PATH ووجود الملف."
    assert OUTPUT_FILE_NAME, "حدد قيمة OUTPUT_FILE_NAME."

    total_batches = (len(ALL_TARGET_LANGUAGES) + BATCH_SIZE - 1) // BATCH_SIZE
    start_idx = BATCH_INDEX * BATCH_SIZE
    end_idx = start_idx + BATCH_SIZE
    current_batch = ALL_TARGET_LANGUAGES[start_idx:end_idx]

    assert current_batch, f"رقم الدفعة BATCH_INDEX={BATCH_INDEX} خارج النطاق (إجمالي الدفعات: {total_batches})."

    with open(INPUT_JSON_PATH, "r", encoding="utf-8") as f:
        source_data = json.load(f)

    os.makedirs(LOCAL_SAVE_DIR, exist_ok=True)
    print(f"تشغيل الدفعة رقم {BATCH_INDEX + 1} من {total_batches} ({len(current_batch)} لغات)...")

    for lang_code, lang_name in current_batch:
        print(f"\n--- ترجمة: {lang_name} ({lang_code}) ---")
        translated_data = translate_json_node(source_data, lang_name)

        lang_dir = os.path.join(LOCAL_SAVE_DIR, lang_code)
        os.makedirs(lang_dir, exist_ok=True)
        local_out_path = os.path.join(lang_dir, OUTPUT_FILE_NAME)

        with open(local_out_path, "w", encoding="utf-8") as out_f:
            json.dump(translated_data, out_f, ensure_ascii=False, indent=2)
            out_f.write("\n")

        print(f"  [محلي] تم حفظ: {local_out_path}")

        clean_base = GITHUB_BASE_PATH.strip("/")
        repo_path = f"{clean_base}/{lang_code}/{OUTPUT_FILE_NAME}" if clean_base else f"{lang_code}/{OUTPUT_FILE_NAME}"
        upload_file_to_github(
            local_file_path=local_out_path,
            repo_file_path=repo_path,
            commit_message=f"chore(i18n): add {lang_code}/{OUTPUT_FILE_NAME}",
        )

    print(f"\nانتهت الدفعة {BATCH_INDEX + 1} من {total_batches} بنجاح!")

run_batch()
