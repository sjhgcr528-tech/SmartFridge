from datetime import datetime, date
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


# --- [가계부 페이지 & 지출 API] ---
@app.route("/ledger")
def ledger_tab():
  today = date.today()
  today_str = today.strftime("%Y-%m-%d")
  current_month_str = today.strftime("%Y-%m")  # 예: "2026-11" (월별 집계 키)
  day_of_month = today.day  # 오늘 날짜(1~31)

  ledger_items = database.get("ledger", [])

  # 오늘 소비량
  today_spent = sum(
      item.get("amount", 0)
      for item in ledger_items
      if item.get("date") == today_str
  )

  # 이번 달 소비량 (월별로 저장된 내역 중 현재 월만 합산 -> 달이 바뀌면 자동 초기화)
  monthly_items = [
      item
      for item in ledger_items
      if item.get("date", "").startswith(current_month_str)
  ]
  monthly_spent = sum(item.get("amount", 0) for item in monthly_items)

  # 하루 평균 소비량 = 오늘까지 쓴 지출(이번 달 지출) / 오늘 날짜
  daily_avg = round(monthly_spent / day_of_month) if day_of_month > 0 else 0

  # 최신순 정렬
  sorted_items = sorted(
      ledger_items,
      key=lambda x: (x.get("date", ""), x.get("id", 0)),
      reverse=True,
  )

  return render_template(
      "Ledger_tab.html",
      today_spent=today_spent,
      monthly_spent=monthly_spent,
      daily_avg=daily_avg,
      current_month=current_month_str,
      day_of_month=day_of_month,
      items=sorted_items,
  )


@app.route("/api/add-expense", methods=["POST"])
def add_expense():
  data = request.json or {}
  title = (data.get("title") or "").strip()
  amount_raw = data.get("amount")
  date_str = (data.get("date") or date.today().strftime("%Y-%m-%d")).strip()

  try:
    amount = int(amount_raw)
  except (TypeError, ValueError):
    return jsonify({"success": False, "message": "금액은 숫자로 입력해주세요."})

  if not title or amount <= 0:
    return jsonify({
        "success": False,
        "message": "내역과 0보다 큰 금액을 입력해주세요.",
    })

  # 날짜 형식 검증
  try:
    datetime.strptime(date_str, "%Y-%m-%d")
  except ValueError:
    date_str = date.today().strftime("%Y-%m-%d")

  month_key = date_str[:7]  # "YYYY-MM"
  new_entry = {
      "id": int(datetime.now().timestamp() * 1000),
      "title": title,
      "amount": amount,
      "date": date_str,
      "month": month_key,
  }

  database.setdefault("ledger", []).append(new_entry)
  save_database(database)
  return jsonify({"success": True, "message": "지출이 등록되었습니다."})


@app.route("/api/delete-expense", methods=["POST"])
def delete_expense():
  data = request.json or {}
  expense_id = data.get("id")
  ledger_items = database.get("ledger", [])
  updated = [item for item in ledger_items if item.get("id") != expense_id]

  if len(updated) != len(ledger_items):
    database["ledger"] = updated
    save_database(database)
    return jsonify({"success": True})

  return jsonify({"success": False, "message": "삭제할 내역을 찾지 못했습니다."})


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


# 1. 식품 추가 및 AI 소비기한 산정 API
@app.route("/api/add-ingredient", methods=["POST"])
def add_ingredient():

    data = request.json
    ingredients = data.get("ingredients", [])

    added_count = 0

    for item in ingredients:

        name = item.get("name")
        storage = item.get("storage")

        if not name:
            continue

        remaining_days = 7

        try:

            prompt = (
                f"식품 이름: {name}, 보관 방법: {storage}. "
                "대한민국 식약처(MFDS) 식품별 권장 소비기한 자료를 근거로 "
                "남은 소비기한을 숫자만 알려줘."
            )

            response = client.models.generate_content(
                model="gemini-3.5-flash",
                contents=prompt
            )

            response_text = response.text.strip()

            digits = "".join(
                filter(str.isdigit, response_text)
            )

            if digits:
                remaining_days = int(digits)

        except Exception as e:

            print(f"[에러 발생] {e}")
            remaining_days = 7

        from datetime import timedelta

        today = date.today()
        expiry_date = today + timedelta(days=remaining_days)

        category_map = {
            "냉장": "InFridge",
            "냉동": "InFreezer",
            "상온": "InCabinet"
        }

        target_category = category_map.get(
            storage,
            "InFridge"
        )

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

        added_count += 1

    save_database(database)

    return jsonify({
        "success": True,
        "message": f"{added_count}개의 식품이 등록되었습니다."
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