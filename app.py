from datetime import datetime, date, timedelta
import json
import os
import re
from flask import Flask, jsonify, render_template, request
from google import genai  # Google GenAI 공식 SDK
from dotenv import load_dotenv


load_dotenv()
app = Flask(__name__)

# 데이터가 저장될 파일 이름
DB_FILE = "database.json"

# Gemini 클라이언트 초기화
client = genai.Client(api_key=os.getenv("GCP_API_KEY"))


def load_database():
  if os.path.exists(DB_FILE):
    with open(DB_FILE, "r", encoding="utf-8") as f:
      try:
        data = json.load(f)
        # 데이터를 불러올 때 오늘 날짜를 기준으로 남은 일수(remaining_days)를 실시간 갱신
        update_remaining_days(data)
        return data
      except json.JSONDecodeError:
        pass
  return {
      "InFridge": [],
      "InFreezer": [],
      "InCabinet": [],
  }


def save_database(data):
  with open(DB_FILE, "w", encoding="utf-8") as f:
    json.dump(data, f, ensure_ascii=False, indent=4)


# 저장된 아이템들의 만료일(expiry_date)을 기준으로 오늘 날짜와 비교해 남은 일수(remaining_days)를 갱신하는 함수
def update_remaining_days(data):
  today = date.today()
  for category in ["InFridge", "InFreezer", "InCabinet"]:
    for item in data.get(category, []):
      if "expiry_date" in item:
        exp_date = datetime.strptime(item["expiry_date"], "%Y-%m-%d").date()
        # 남은 일수 계산 (만료일 - 오늘)
        delta = (exp_date - today).days
        item["remaining_days"] = delta

        # 남은 일수에 따라 상태(status) 자동 갱신
        if delta < 0:
          item["status"] = "danger"  # 만료됨
        elif delta <= 7:
          item["status"] = "warning"  # 임박
        else:
          item["status"] = "safe"  # 안전
  save_database(data)


# 서버가 시작될 때 데이터 불러오기 및 디데이 갱신
database = load_database()


@app.route("/")
def home():
  return render_template("Fridge_tab.html")


@app.route("/summary")
def summary_tab():
  all_items = (
      database["InFridge"] + database["InFreezer"] + database["InCabinet"]
  )
  total_count = len(all_items)
  warning_count = sum(
      1 for item in all_items if item.get("status") == "warning"
  )
  danger_count = sum(1 for item in all_items if item.get("status") == "danger")
  safe_count = total_count - warning_count - danger_count

  if total_count > 0:
    safe_pct = (safe_count / total_count) * 100
    warning_pct = safe_pct + (warning_count / total_count) * 100
  else:
    safe_pct = 0
    warning_pct = 0

  alert_items = [
      item for item in all_items if item.get("status") in ["warning", "danger"]
  ]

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
def recipes_tab():
  return render_template("Recipes_tab.html")


@app.route("/InFirdge.html")
def in_fridge():
  return render_template("InFirdge.html", items=database["InFridge"])


@app.route("/InFreezer.html")
def in_freezer():
  return render_template("InFreezer.html", items=database["InFreezer"])


@app.route("/InCabinet.html")
def in_cabinet():
  return render_template("InCabinet.html", items=database["InCabinet"])


# --- [AI 기반 레시피 추천 API] ---
@app.route("/api/recommend-recipes", methods=["GET"])
def recommend_recipes():
  all_items = (
      database.get("InFridge", [])
      + database.get("InFreezer", [])
      + database.get("InCabinet", [])
  )
  ingredient_names = [
      item["name"] for item in all_items if item.get("name")
  ]

  if not ingredient_names:
    return jsonify({
        "success": True,
        "recipes": [],
        "message": "등록된 식재료가 없습니다.",
    })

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
    response = client.models.generate_content(
        model="gemini-3.5-flash", contents=prompt
    )
    res_text = response.text.strip()

    # JSON 형식이 아닌 마크다운 텍스트 처리
    if res_text.startswith("```json"):
      res_text = res_text.replace("```json", "").replace("```", "").strip()

    recipes = json.loads(res_text)
  except Exception as e:
    print(f"[AI 레시피 추천 에러]: {e}")
    # 기본 예시 레시피
    recipes = [{
        "title": f"{ingredient_names[0]} 활용 요리",
        "match_rate": "80%",
        "ingredients": ingredient_names[:3],
        "search_query": f"{ingredient_names[0]} 레시피",
    }]

  return jsonify({"success": True, "recipes": recipes})


DEFAULT_DAYS = 7  # AI 분석에 실패했을 때 쓰는 임시 소비기한
# 앞의 모델이 실패하면(사용량 초과 등) 다음 모델로 다시 시도
EXPIRY_MODELS = ["gemini-3.5-flash", "gemini-3.5-flash-lite"]


# AI가 기준으로 삼을 보관 방법별 참고값
# - 냉장 가공식품: 식약처 소비기한 참고값 (제조 직후, 미개봉 기준)
# - 냉장 신선식품/냉동: 식약처 권장 냉동 기간, 미국 FoodSafety.gov 보관표 등
STORAGE_GUIDES = {
    "냉장": (
        "김치 35일, 두부 23일, 햄 57일, 어묵 42일, 빵류 31일, "
        "발효유(요구르트) 32일, 가공유(딸기우유 등) 24일, 과채주스 35일, "
        "생선 1~2일, 다진 고기 1~2일, 생닭 1~2일, "
        "덩어리 소고기/돼지고기 3~5일, 조리한 음식과 국 3~4일"
    ),
    "냉동": (
        "익히지 않은 생선/해산물 90일, 익힌 생선 30일, 햄/베이컨 등 가공육 60일, "
        "익히지 않은 소고기 덩어리 365일, 돼지고기 120일, 다진 고기 90~120일, "
        "생닭 한 마리 365일, 토막 닭 270일, 채소/과일 240~365일, "
        "조리한 음식과 국 60~90일"
    ),
    "상온": (
        "직사광선이 없는 서늘한 실내 기준. 냉장이 필요한 식품(고기, 생선, 우유, "
        "두부, 조리한 음식 등)은 1일로 답하고, 라면/통조림/과자처럼 "
        "상온용으로 포장된 식품은 미개봉 기준으로 답할 것"
    ),
}
MAX_FREEZER_DAYS = 365  # 냉동 보관 상한(일)

# 냉장 보관 상한(일): AI가 이보다 길게 답하면 이 값으로 줄임
# 우유는 흰 우유 참고값이 없어서 가공유(24일) 값을 상한으로 사용
MAX_FRIDGE_DAYS = {"김치": 35, "두부": 23, "햄": 57, "어묵": 42, "우유": 24}


# AI가 너무 길게 답하면 보관 방법에 맞는 상한으로 줄이는 함수
def limit_days(food, days):
  if food["storage"] == "냉장":
    return min(days, MAX_FRIDGE_DAYS.get(food["name"], days))
  if food["storage"] == "냉동":
    return min(days, MAX_FREEZER_DAYS)
  return days


# AI 오류를 화면에 보여줄 짧은 설명으로 바꾸는 함수
def explain_ai_error(e):
  code = getattr(e, "code", None)
  if code == 429:
    return "API 사용량 한도 초과 (429)"
  if code in (400, 401, 403):
    return f"API 키 또는 권한 문제 ({code})"
  if code == 404:
    return "AI 모델을 찾을 수 없음 (404)"
  if code in (500, 503, 504):
    return f"AI 서버가 혼잡함 ({code})"
  return f"{type(e).__name__}"


# 여러 식품의 소비기한을 AI에게 한 번에 물어보는 함수
# 반환값: (일수 목록 또는 None, 실패 이유 또는 None)
def ask_expiry_days(foods):
  food_lines = "\n".join(
      f"{i}. {food['name']} (보관: {food['storage']})"
      for i, food in enumerate(foods, 1)
  )
  # 이번에 등록하는 보관 방법의 기준만 골라서 전달
  used = {food["storage"] for food in foods}
  guide_lines = "\n".join(
      f"  * {storage}: {guide}"
      for storage, guide in STORAGE_GUIDES.items() if storage in used
  )
  prompt = (
      "대한민국 식약처(MFDS) 식품별 권장 소비기한 자료를 참고해서, "
      "아래 식품을 오늘 구매했을 때 보관 방법에 따른 소비기한을 일(day) 단위로 추정해줘.\n"
      "- 포장 식품은 개봉하지 않은 상태를 기준으로 하고, 개봉 후 기한으로 답하지 마.\n"
      "- 유통기한이 지난 뒤에 더 먹을 수 있다고 알려진 기간은 더하지 마.\n"
      "- 흰 우유는 가공유 참고값보다 길게 답하지 마.\n"
      "- 같은 식품이라도 냉장, 냉동, 상온에 따라 기간이 다르니, 각 식품의 보관 방법에 맞는 기준만 적용해줘.\n"
      f"- 보관 방법별 참고값:\n{guide_lines}\n"
      "- 같거나 비슷한 식품은 해당 보관 방법의 참고값을 기준으로 하되, 넘지는 마.\n"
      "- 고기, 생선, 채소, 과일 같은 신선식품은 안전하게 짧은 쪽으로 답해줘.\n"
      f"{food_lines}\n"
      f"범위가 아닌 정수 하나씩, 같은 순서로 {len(foods)}개를 담은 "
      "JSON 배열만 답해줘. 예시: [14, 30]"
  )

  reason = None
  for model in EXPIRY_MODELS:
    try:
      response = client.models.generate_content(model=model, contents=prompt)
      match = re.search(r"\[[\d\s,]+\]", response.text or "")
      days = json.loads(match.group()) if match else []
      if len(days) == len(foods) and all(0 < d <= 3650 for d in days):
        return [limit_days(food, d) for food, d in zip(foods, days)], None
      print(f"[AI 응답 형식 오류] {model}: {response.text}")
      reason = reason or "AI 응답 형식 오류"
    except Exception as e:
      print(f"[에러 발생] {model}: {e}")
      reason = reason or explain_ai_error(e)
  return None, reason


# 1. 식품 추가 및 AI 소비기한 산정 API
@app.route("/api/add-ingredient", methods=["POST"])
def add_ingredient():
  data = request.json
  foods = [
      {"name": item["name"].strip(), "storage": item.get("storage") or "냉장"}
      for item in (data.get("ingredients") or [data])
      if (item.get("name") or "").strip()
  ]
  if not foods:
    return jsonify({"success": False, "message": "상품 이름을 입력해주세요."})

  days_list, fail_reason = ask_expiry_days(foods)
  if days_list is None:
    days_list = [DEFAULT_DAYS] * len(foods)

  category_map = {"냉장": "InFridge", "냉동": "InFreezer", "상온": "InCabinet"}
  for food, remaining_days in zip(foods, days_list):
    target_category = category_map.get(food["storage"], "InFridge")
    expiry_date = date.today() + timedelta(days=remaining_days)
    database[target_category].append({
        "name": food["name"],
        "remaining_days": remaining_days,
        "expiry_date": expiry_date.strftime("%Y-%m-%d"),
        "registered_at": datetime.now().astimezone().isoformat(),
        "status": "warning" if remaining_days <= 7 else "safe",
    })
  save_database(database)

  message = f"{len(foods)}개의 식품이 등록되었습니다."
  if fail_reason:
    message += (
        f"\n\n※ AI 분석에 실패해서 소비기한을 임시로 {DEFAULT_DAYS}일로 넣었어요."
        f"\n원인: {fail_reason}"
    )
  return jsonify({
      "success": True,
      "message": message,
      "category": target_category,
  })


@app.route("/api/delete-ingredient", methods=["POST"])
def delete_ingredient():
  data = request.json
  storage = data.get("storage")
  index = data.get("index")

  if storage in database and 0 <= index < len(database[storage]):
    deleted_item = database[storage].pop(index)
    save_database(database)
    return jsonify({
        "success": True,
        "message": f"{deleted_item['name']} 삭제 완료!",
    })

  return jsonify({"success": False, "message": "삭제 실패"})


if __name__ == "__main__":
  app.run(debug=True)