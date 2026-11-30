from datetime import datetime, date, timedelta
from functools import wraps
import hashlib
import json
import os
from flask import Flask, jsonify, render_template, request, session, redirect, url_for
from google import genai

app = Flask(__name__)
# 세션을 암호화하기 위한 비밀키 (배포 시 임의의 복잡한 문자열로 변경 권장)
app.secret_key = "smart-fridge-secret-key-change-this"

# 사용자별 DB 파일들이 저장될 폴더 자동 생성
DB_FOLDER = "databases"
os.makedirs(DB_FOLDER, exist_ok=True)


# --- [핵심 1] 로그인 체크 데코레이터 ---
def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if "api_key" not in session:
            # API 요청인 경우 JSON 에러 반환, 페이지 요청인 경우 로그인 화면으로 이동
            if request.path.startswith("/api/"):
                return jsonify({"success": False, "message": "로그인이 필요합니다."}), 401
            return redirect(url_for("login"))
        return f(*args, **kwargs)
    return decorated_function


# --- [핵심 2] 사용자별 고유 DB 파일 경로 생성 ---
def get_user_db_path():
    # API 키를 SHA-256으로 암호화(해시)해서 앞 16글자를 파일명으로 사용
    api_key = session["api_key"]
    key_hash = hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:16]
    return os.path.join(DB_FOLDER, f"db_{key_hash}.json")


# --- [핵심 3] 현재 로그인한 사용자의 Gemini 클라이언트 생성 ---
def get_genai_client():
    return genai.Client(api_key=session["api_key"])


def save_database(data):
    db_path = get_user_db_path()
    with open(db_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=4)


def update_remaining_days(data):
    today = date.today()
    for category in ["InFridge", "InFreezer", "InCabinet"]:
        for item in data.get(category, []):
            if "expiry_date" in item:
                exp_date = datetime.strptime(item["expiry_date"], "%Y-%m-%d").date()
                delta = (exp_date - today).days
                item["remaining_days"] = delta

                if delta < 0:
                    item["status"] = "danger"
                elif delta <= 7:
                    item["status"] = "warning"
                else:
                    item["status"] = "safe"
    save_database(data)


def load_database():
    db_path = get_user_db_path()
    if os.path.exists(db_path):
        with open(db_path, "r", encoding="utf-8") as f:
            try:
                data = json.load(f)
                update_remaining_days(data)
                return data
            except json.JSONDecodeError:
                pass
    # 처음 로그인한 사용자라면 빈 냉장고 DB 파일을 새로 생성해서 저장
    empty_db = {"InFridge": [], "InFreezer": [], "InCabinet": []}
    save_database(empty_db)
    return empty_db


# --- [로그인 / 로그아웃 라우트] ---
@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        api_key = request.form.get("api_key", "").strip()

        if not api_key:
            return render_template("login.html", error="API 키를 입력해주세요.")

        # 입력한 API 키가 실제로 유효한지 가볍게 테스트
        try:
            test_client = genai.Client(api_key=api_key)
            test_client.models.generate_content(
                model="gemini-3.5-flash-lite",
                contents="ok"
            )
        except Exception as e:
            print(f"[API 키 인증 실패]: {e}")
            return render_template("login.html", error="유효하지 않은 API 키입니다. 다시 확인해주세요.")

        # 인증 통과 시 세션에 저장 & 전용 DB 생성/불러오기
        session["api_key"] = api_key
        load_database()
        return redirect(url_for("home"))

    return render_template("login.html")


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


# --- [메인 페이지 라우트] ---
@app.route("/")
@login_required
def home():
    return render_template("Fridge_tab.html")


@app.route("/summary")
@login_required
def summary_tab():
    database = load_database()
    all_items = database["InFridge"] + database["InFreezer"] + database["InCabinet"]
    total_count = len(all_items)
    warning_count = sum(1 for item in all_items if item.get("status") == "warning")
    danger_count = sum(1 for item in all_items if item.get("status") == "danger")
    safe_count = total_count - warning_count - danger_count

    if total_count > 0:
        safe_pct = (safe_count / total_count) * 100
        warning_pct = safe_pct + (warning_count / total_count) * 100
    else:
        safe_pct = 0
        warning_pct = 0

    alert_items = [item for item in all_items if item.get("status") in ["warning", "danger"]]

    return render_template(
        "Summay_tab.html",
        total_count=total_count,
        warning_count=warning_count,
        danger_count=danger_count,
        safe_pct=safe_pct,
        warning_pct=warning_pct,
        alert_items=alert_items,
    )


@app.route("/recipes")
@login_required
def recipes_tab():
    return render_template("Recipes_tab.html")


@app.route("/InFirdge.html")
@login_required
def in_fridge():
    database = load_database()
    return render_template("InFirdge.html", items=database["InFridge"])


@app.route("/InFreezer.html")
@login_required
def in_freezer():
    database = load_database()
    return render_template("InFreezer.html", items=database["InFreezer"])


@app.route("/InCabinet.html")
@login_required
def in_cabinet():
    database = load_database()
    return render_template("InCabinet.html", items=database["InCabinet"])


# --- [AI 기반 레시피 추천 API] ---
@app.route("/api/recommend-recipes", methods=["GET"])
@login_required
def recommend_recipes():
    database = load_database()
    all_items = (
        database.get("InFridge", [])
        + database.get("InFreezer", [])
        + database.get("InCabinet", [])
    )
    ingredient_names = [
        item["name"]
        for item in all_items
        if item.get("name") and item.get("status") != "danger" and item.get("remaining_days", 0) >= 0
    ]

    if not ingredient_names:
        return jsonify({"success": True, "recipes": [], "message": "사용가능한 식재료가 없습니다."})

    prompt = f"""
    현재 냉장고에 있는 재료 목록: {', '.join(ingredient_names)}

    위 재료들을 활용해서 만들 수 있는 최적의 요리 3가지를 추천해줘.
    반드시 아래와 같은 Strict JSON 형식 배열로만 답변해줘. 설명이나 줄바꿈 텍스트는 빼고 오직 JSON만 반환해줘.

    [
      {{
        "title": "요리 이름",
        "match_rate": "95%",
        "ingredients": ["사용한 재료1", "사용한 재료2"],
        "search_query": "유튜브 검색어 (예: 김치볶음밥 레시피)"
      }}
    ]
    """

    try:
        client = get_genai_client()
        response = client.models.generate_content(model="gemini-3.5-flash", contents=prompt)
        res_text = response.text.strip()

        if res_text.startswith("```json"):
            res_text = res_text.replace("```json", "").replace("```", "").strip()

        recipes = json.loads(res_text)
    except Exception as e:
        print(f"[AI 레시피 추천 에러]: {e}")
        recipes = [{
            "title": f"{ingredient_names[0]} 활용 요리",
            "match_rate": "80%",
            "ingredients": ingredient_names[:3],
            "search_query": f"{ingredient_names[0]} 레시피",
        }]

    return jsonify({"success": True, "recipes": recipes})


# --- [식품 추가 및 AI 소비기한 산정 API] ---
@app.route("/api/add-ingredient", methods=["POST"])
@login_required
def add_ingredient():
    database = load_database()
    data = request.json
    name = data.get("name")
    storage = data.get("storage")
    remaining_days = 7

    try:
        client = get_genai_client()
        prompt = (
            f"식품 이름: {name}, 보관 방법: {storage}. 대한민국 식약처(MFDS) "
            "식품별 권장 소비기한 자료를 근거로, 이 식품의 해당 보관 방법에서의 "
            "남은 유통기한(소비기한)을 오직 일(day) 단위 숫자만 알려줘. 예시: 14"
        )
        response = client.models.generate_content(model="gemini-3.5-flash-lite", contents=prompt)
        response_text = response.text.strip()
        digits = "".join(filter(str.isdigit, response_text))
        if digits:
            remaining_days = int(digits)
    except Exception as e:
        print(f"[에러 발생] AI 연동 중 오류가 발생했습니다: {e}")
        remaining_days = 7

    today = date.today()
    expiry_date = today + timedelta(days=remaining_days)

    category_map = {"냉장": "InFridge", "냉동": "InFreezer", "상온": "InCabinet"}
    target_category = category_map.get(storage, "InFridge")

    if remaining_days < 0:
        status = "danger"
    elif remaining_days <= 7:
        status = "warning"
    else:
        status = "safe"

    new_item = {
        "name": name,
        "remaining_days": remaining_days,
        "expiry_date": expiry_date.strftime("%Y-%m-%d"),
        "status": status,
    }

    database[target_category].append(new_item)
    save_database(database)

    return jsonify({
        "success": True,
        "category": target_category,
        "message": f"{target_category}에 {name}(D-{remaining_days}) 등록됨",
    })


# --- [식품 삭제 API] ---
@app.route("/api/delete-ingredient", methods=["POST"])
@login_required
def delete_ingredient():
    database = load_database()
    data = request.json
    storage = data.get("storage")
    index = data.get("index")

    if storage in database and 0 <= index < len(database[storage]):
        deleted_item = database[storage].pop(index)
        save_database(database)
        return jsonify({"success": True, "message": f"{deleted_item['name']} 삭제 완료!"})

    return jsonify({"success": False, "message": "삭제 실패"})


if __name__ == "__main__":
    app.run(debug=True)
