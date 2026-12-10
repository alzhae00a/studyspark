import json
import os
import secrets
from datetime import date, datetime, timedelta

from flask import (Blueprint, render_template, request, redirect, url_for, flash,
                   session, jsonify, abort, send_from_directory, current_app, make_response)
from flask_login import login_user, logout_user, login_required, current_user
from sqlalchemy import or_, func

from .models import db, User, Deck, Card, Review, QuizQuestion, QuizAttempt
from . import ai, srs, gamification as gm
from .i18n import translate

bp = Blueprint("main", __name__)


def t(key):
    return translate(key, session.get("lang", "ar"))


def can_view(deck):
    """Public decks, your own decks, and decks opened through a valid share link."""
    if deck.is_public:
        return True
    if current_user.is_authenticated and deck.user_id == current_user.id:
        return True
    return bool(deck.share_token) and deck.share_token in session.get("shared", [])


def get_deck_or_404(deck_id, must_own=False):
    deck = db.session.get(Deck, deck_id) or abort(404)
    is_owner = current_user.is_authenticated and deck.user_id == current_user.id
    if must_own and not is_owner:
        abort(403)
    if not can_view(deck):
        abort(403)
    return deck


CARD_LIMIT = 40


def daily_ai_limit():
    """Optional cap to protect your API bill. 0 (default) = unlimited for everyone."""
    return int(os.environ.get("AI_DAILY_LIMIT", "0"))


def ai_left(user):
    limit = daily_ai_limit()
    if not limit:
        return None  # unlimited
    used = user.ai_uses_today if user.ai_uses_date == date.today() else 0
    return max(0, limit - used)


def use_ai(user):
    """Count one AI use. Returns False only when a daily cap is set and reached."""
    limit = daily_ai_limit()
    if not limit:
        return True
    if user.ai_uses_date != date.today():
        user.ai_uses_date, user.ai_uses_today = date.today(), 0
    if user.ai_uses_today >= limit:
        return False
    user.ai_uses_today += 1
    return True


def save_deck(title, lang, cards, questions):
    deck = Deck(user_id=current_user.id, title=(title or "Deck")[:200], language=lang)
    db.session.add(deck)
    db.session.flush()
    for c in cards:
        db.session.add(Card(deck_id=deck.id, front=c["front"], back=c["back"]))
    for q in questions:
        db.session.add(QuizQuestion(deck_id=deck.id, question=q["question"],
                                    options_json=json.dumps(q["options"], ensure_ascii=False),
                                    answer_index=q["answer_index"], explanation=q["explanation"]))
    gm.award(current_user, gm.XP_DECK_CREATED)
    db.session.commit()
    return deck


def due_count(user_id, deck):
    """Cards due today = never reviewed + reviewed with due_date <= today."""
    card_ids = [c.id for c in deck.cards]
    if not card_ids:
        return 0
    reviewed = {r.card_id: r for r in Review.query.filter(Review.user_id == user_id, Review.card_id.in_(card_ids))}
    today = date.today()
    return sum(1 for cid in card_ids if cid not in reviewed or reviewed[cid].due_date <= today)


# ---------------- pages ----------------

@bp.route("/healthz")
def healthz():
    return "ok"


@bp.route("/lang/<code>")
def set_lang(code):
    if code in ("ar", "en"):
        session["lang"] = code
    return redirect(request.referrer or url_for("main.index"))


@bp.route("/")
def index():
    if current_user.is_authenticated:
        return redirect(url_for("main.dashboard"))
    return render_template("index.html")


@bp.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        email = request.form.get("email", "").strip().lower()
        pw = request.form.get("password", "")
        if not username or "@" not in email or len(pw) < 6:
            flash(t("err_fields"), "error")
        elif User.query.filter(or_(User.username == username, User.email == email)).first():
            flash(t("err_taken"), "error")
        else:
            u = User(username=username, email=email)
            u.set_password(pw)
            db.session.add(u)
            db.session.commit()
            login_user(u)
            flash(t("welcome"), "success")
            return redirect(url_for("main.dashboard"))
    return render_template("auth.html", mode="register")


@bp.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        ident = request.form.get("username", "").strip()
        u = User.query.filter(or_(User.username == ident, User.email == ident.lower())).first()
        if u and u.check_password(request.form.get("password", "")):
            login_user(u, remember=True)
            return redirect(request.args.get("next") or url_for("main.dashboard"))
        flash(t("err_login"), "error")
    return render_template("auth.html", mode="login")


@bp.route("/logout")
def logout():
    logout_user()
    return redirect(url_for("main.index"))


@bp.route("/dashboard")
@login_required
def dashboard():
    decks = Deck.query.filter_by(user_id=current_user.id).order_by(Deck.created_at.desc()).all()
    deck_info = [(d, due_count(current_user.id, d)) for d in decks]
    lvl, into, need = gm.level_progress(current_user.xp)
    # a streak is broken if the last study day is older than yesterday
    streak = current_user.streak if current_user.last_study_date and (date.today() - current_user.last_study_date).days <= 1 else 0
    return render_template("dashboard.html", deck_info=deck_info, level=lvl, into=into, need=need,
                           streak=streak, badges=gm.badges_for(current_user),
                           total_due=sum(n for _, n in deck_info))


@bp.route("/decks/new", methods=["GET", "POST"])
@login_required
def new_deck():
    ctx = {"ai_left": ai_left(current_user), "card_limit": CARD_LIMIT}
    if request.method == "GET":
        return render_template("new_deck.html", form={}, tab=request.args.get("tab", "text"), **ctx)

    form, tab = request.form, request.form.get("source", "text")
    content_lang = form.get("content_lang", "ar")
    retry = lambda: render_template("new_deck.html", form=form, tab=tab, **ctx)

    # --- Import from Quizlet / Anki / CSV (no AI needed) ---
    if tab == "import":
        cards = ai.parse_import(form.get("import_text", ""))
        if len(cards) < 2:
            flash(t("err_import"), "error")
            return retry()
        deck = save_deck(form.get("title", "").strip() or cards[0]["front"], content_lang,
                         cards, ai.cards_to_questions(cards, 10))
        flash(t("deck_created"), "success")
        return redirect(url_for("main.deck_view", deck_id=deck.id))

    # --- AI sources: text / PDF / YouTube ---
    text = ""
    try:
        if tab == "youtube":
            text = ai.youtube_transcript(form.get("youtube_url", ""))
        else:
            text = form.get("text", "")
            pdf = request.files.get("pdf")
            if pdf and pdf.filename:
                text = (text + "\n" + ai.extract_pdf_text(pdf)).strip()
    except Exception as e:
        flash(f"{t('err_source')} {e}", "error")
        return retry()
    if not text.strip():
        flash(t("err_no_input"), "error")
        return retry()

    if not use_ai(current_user):
        db.session.rollback()
        flash(t("err_limit"), "error")
        return retry()

    try:
        n_cards = min(max(int(form.get("n_cards", 15)), 3), ctx["card_limit"])
        n_q = min(max(int(form.get("n_questions", 8)), 0), 25)
    except ValueError:
        n_cards, n_q = 15, 8
    try:
        result = ai.generate(text, n_cards, n_q, content_lang)
    except Exception as e:
        db.session.rollback()
        flash(f"{t('err_ai')} {e}", "error")
        return retry()

    deck = save_deck(form.get("title", "").strip() or result["title"], content_lang,
                     result["cards"], result["questions"])
    flash(t("deck_created"), "success")
    return redirect(url_for("main.deck_view", deck_id=deck.id))


@bp.route("/decks/<int:deck_id>")
def deck_view(deck_id):
    deck = get_deck_or_404(deck_id)
    is_owner = current_user.is_authenticated and deck.user_id == current_user.id
    due = due_count(current_user.id, deck) if current_user.is_authenticated else 0
    # link a non-owner can pass on: the public page, or the share link they came in with
    viewer_share_url = None
    if not is_owner:
        if deck.is_public:
            viewer_share_url = url_for("main.deck_view", deck_id=deck.id, _external=True)
        elif deck.share_token:
            viewer_share_url = url_for("main.open_shared", token=deck.share_token, _external=True)
    return render_template("deck.html", deck=deck, is_owner=is_owner, due=due, viewer_share_url=viewer_share_url)


@bp.route("/decks/<int:deck_id>/cards", methods=["POST"])
@login_required
def add_card(deck_id):
    deck = get_deck_or_404(deck_id, must_own=True)
    front, back = request.form.get("front", "").strip(), request.form.get("back", "").strip()
    if front and back:
        db.session.add(Card(deck_id=deck.id, front=front, back=back))
        db.session.commit()
    return redirect(url_for("main.deck_view", deck_id=deck.id))


@bp.route("/cards/<int:card_id>/edit", methods=["POST"])
@login_required
def edit_card(card_id):
    card = db.session.get(Card, card_id) or abort(404)
    if card.deck.user_id != current_user.id:
        abort(403)
    front, back = request.form.get("front", "").strip(), request.form.get("back", "").strip()
    if front and back:
        card.front, card.back = front, back
        db.session.commit()
    return redirect(url_for("main.deck_view", deck_id=card.deck_id) + f"#card-{card.id}")


@bp.route("/decks/<int:deck_id>/rename", methods=["POST"])
@login_required
def rename_deck(deck_id):
    deck = get_deck_or_404(deck_id, must_own=True)
    title = request.form.get("title", "").strip()
    if title:
        deck.title = title[:200]
        db.session.commit()
    return redirect(url_for("main.deck_view", deck_id=deck.id))


@bp.route("/decks/<int:deck_id>/questions/rebuild", methods=["POST"])
@login_required
def rebuild_questions(deck_id):
    """Rebuild the quiz from the deck's current cards (useful after editing or importing)."""
    deck = get_deck_or_404(deck_id, must_own=True)
    QuizQuestion.query.filter_by(deck_id=deck.id).delete()
    cards = [{"front": c.front, "back": c.back} for c in deck.cards]
    for q in ai.cards_to_questions(cards, 15):
        db.session.add(QuizQuestion(deck_id=deck.id, question=q["question"],
                                    options_json=json.dumps(q["options"], ensure_ascii=False),
                                    answer_index=q["answer_index"], explanation=""))
    db.session.commit()
    return redirect(url_for("main.deck_view", deck_id=deck.id))


@bp.route("/cards/<int:card_id>/delete", methods=["POST"])
@login_required
def delete_card(card_id):
    card = db.session.get(Card, card_id) or abort(404)
    if card.deck.user_id != current_user.id:
        abort(403)
    deck_id = card.deck_id
    db.session.delete(card)
    db.session.commit()
    return redirect(url_for("main.deck_view", deck_id=deck_id))


@bp.route("/decks/<int:deck_id>/delete", methods=["POST"])
@login_required
def delete_deck(deck_id):
    deck = get_deck_or_404(deck_id, must_own=True)
    QuizAttempt.query.filter_by(deck_id=deck.id).delete()
    db.session.delete(deck)
    db.session.commit()
    flash(t("deck_deleted"), "success")
    return redirect(url_for("main.dashboard"))


@bp.route("/decks/<int:deck_id>/visibility", methods=["POST"])
@login_required
def toggle_public(deck_id):
    deck = get_deck_or_404(deck_id, must_own=True)
    deck.is_public = not deck.is_public
    db.session.commit()
    return redirect(url_for("main.deck_view", deck_id=deck.id))


@bp.route("/decks/<int:deck_id>/share", methods=["POST"])
@login_required
def share_deck(deck_id):
    """Create (or return) the deck's private share link."""
    deck = get_deck_or_404(deck_id, must_own=True)
    if not deck.share_token:
        deck.share_token = secrets.token_urlsafe(12)
        db.session.commit()
    return jsonify(url=url_for("main.open_shared", token=deck.share_token, _external=True))


@bp.route("/decks/<int:deck_id>/share/revoke", methods=["POST"])
@login_required
def revoke_share(deck_id):
    deck = get_deck_or_404(deck_id, must_own=True)
    deck.share_token = None
    db.session.commit()
    flash(t("share_revoked"), "success")
    return redirect(url_for("main.deck_view", deck_id=deck.id))


@bp.route("/s/<token>")
def open_shared(token):
    deck = Deck.query.filter_by(share_token=token).first()
    if not deck:
        flash(t("share_invalid"), "error")
        return redirect(url_for("main.index"))
    shared = session.get("shared", [])
    if token not in shared:
        session["shared"] = (shared + [token])[-50:]
    return redirect(url_for("main.deck_view", deck_id=deck.id))


@bp.route("/decks/<int:deck_id>/copy", methods=["POST"])
@login_required
def copy_deck(deck_id):
    src = get_deck_or_404(deck_id)
    deck = Deck(user_id=current_user.id, title=src.title, description=src.description, language=src.language)
    db.session.add(deck)
    db.session.flush()
    for c in src.cards:
        db.session.add(Card(deck_id=deck.id, front=c.front, back=c.back))
    for q in src.questions:
        db.session.add(QuizQuestion(deck_id=deck.id, question=q.question, options_json=q.options_json,
                                    answer_index=q.answer_index, explanation=q.explanation))
    db.session.commit()
    flash(t("deck_copied"), "success")
    return redirect(url_for("main.deck_view", deck_id=deck.id))


@bp.route("/explore")
def explore():
    q = request.args.get("q", "").strip()
    query = Deck.query.filter_by(is_public=True)
    if q:
        query = query.filter(Deck.title.ilike(f"%{q}%"))
    decks = query.order_by(Deck.created_at.desc()).limit(60).all()
    return render_template("explore.html", decks=decks, q=q)


@bp.route("/leaderboard")
def leaderboard():
    users = User.query.order_by(User.xp.desc()).limit(50).all()
    return render_template("leaderboard.html", users=users, level_for=gm.level_for)


# ---------------- Memorise (spaced repetition) ----------------

@bp.route("/decks/<int:deck_id>/study")
@login_required
def study(deck_id):
    deck = get_deck_or_404(deck_id)
    today = date.today()
    reviews = {r.card_id: r for r in Review.query.filter(
        Review.user_id == current_user.id, Review.card_id.in_([c.id for c in deck.cards]))}
    due = [c for c in deck.cards if c.id not in reviews or reviews[c.id].due_date <= today]
    # never-seen cards last, overdue cards first
    due.sort(key=lambda c: (c.id not in reviews, reviews[c.id].due_date if c.id in reviews else today))
    cards = [{"id": c.id, "front": c.front, "back": c.back} for c in due]
    return render_template("study.html", deck=deck, cards=cards)


@bp.route("/api/review", methods=["POST"])
@login_required
def api_review():
    data = request.get_json(force=True)
    card = db.session.get(Card, int(data.get("card_id", 0))) or abort(404)
    button = data.get("button")
    if button not in srs.GRADES:
        abort(400)
    if not can_view(card.deck):
        abort(403)
    review = Review.query.filter_by(user_id=current_user.id, card_id=card.id).first()
    if not review:
        review = Review(user_id=current_user.id, card_id=card.id, ease=2.5, interval=0, repetitions=0)
        db.session.add(review)
    srs.schedule(review, button)
    review.last_reviewed = datetime.utcnow()
    xp = gm.XP_REVIEW_AGAIN if button == "again" else gm.XP_REVIEW_CORRECT
    gm.award(current_user, xp)
    current_user.cards_reviewed += 1
    db.session.commit()
    return jsonify(ok=True, xp=xp, total_xp=current_user.xp, interval=review.interval,
                   repeat=review.interval == 0, streak=current_user.streak)


# ---------------- Quiz ----------------

@bp.route("/decks/<int:deck_id>/quiz")
@login_required
def quiz(deck_id):
    deck = get_deck_or_404(deck_id)
    questions = [{"id": q.id, "question": q.question, "options": q.options} for q in deck.questions]
    return render_template("quiz.html", deck=deck, questions=questions)


@bp.route("/api/quiz/<int:deck_id>/answer", methods=["POST"])
@login_required
def api_quiz_answer(deck_id):
    """Check one answer (keeps the correct answer off the page until answered)."""
    deck = get_deck_or_404(deck_id)
    data = request.get_json(force=True)
    q = QuizQuestion.query.filter_by(id=int(data.get("question_id", 0)), deck_id=deck.id).first() or abort(404)
    choice = int(data.get("choice", -1))
    return jsonify(correct=choice == q.answer_index, answer_index=q.answer_index, explanation=q.explanation)


@bp.route("/api/quiz/<int:deck_id>/finish", methods=["POST"])
@login_required
def api_quiz_finish(deck_id):
    deck = get_deck_or_404(deck_id)
    answers = request.get_json(force=True).get("answers", {})
    questions = {q.id: q for q in deck.questions}
    score = sum(1 for qid, choice in answers.items()
                if int(qid) in questions and questions[int(qid)].answer_index == int(choice))
    total = len(questions)
    xp = score * gm.XP_QUIZ_CORRECT
    if total and score == total:
        xp += gm.XP_QUIZ_PERFECT_BONUS
        current_user.perfect_quizzes += 1
    current_user.quizzes_taken += 1
    gm.award(current_user, xp)
    db.session.add(QuizAttempt(user_id=current_user.id, deck_id=deck.id, score=score, total=total))
    db.session.commit()
    return jsonify(score=score, total=total, xp=xp, total_xp=current_user.xp)


# ---------------- "Explain it to me" ----------------

@bp.route("/api/explain", methods=["POST"])
@login_required
def api_explain():
    data = request.get_json(force=True)
    chosen = None
    if data.get("question_id"):
        q = db.session.get(QuizQuestion, int(data["question_id"])) or abort(404)
        deck = q.deck
        question, correct = q.question, q.options[q.answer_index]
        if data.get("choice") is not None and 0 <= int(data["choice"]) < len(q.options):
            chosen = q.options[int(data["choice"])]
    elif data.get("card_id"):
        c = db.session.get(Card, int(data["card_id"])) or abort(404)
        deck, question, correct = c.deck, c.front, c.back
    else:
        abort(400)
    if not can_view(deck):
        abort(403)
    if not use_ai(current_user):
        db.session.rollback()
        return jsonify(error=t("err_limit")), 429
    try:
        text = ai.explain(question, correct, chosen, deck.language or session.get("lang", "ar"))
    except Exception as e:
        db.session.rollback()
        return jsonify(error=f"{t('err_ai')} {e}"), 502
    db.session.commit()
    return jsonify(explanation=text, ai_left=ai_left(current_user))


# ---------------- PWA ----------------

@bp.route("/sw.js")
def service_worker():
    resp = make_response(send_from_directory(current_app.static_folder, "sw.js"))
    resp.headers["Content-Type"] = "application/javascript"
    resp.headers["Service-Worker-Allowed"] = "/"
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@bp.route("/manifest.webmanifest")
def manifest():
    lang = session.get("lang", "ar")
    data = {
        "name": t("app_name"), "short_name": t("app_name"), "start_url": "/dashboard", "scope": "/",
        "display": "standalone", "background_color": "#f6f4ff", "theme_color": "#6c4cf5",
        "lang": lang, "dir": "rtl" if lang == "ar" else "ltr", "description": t("tagline"),
        "icons": [
            {"src": url_for("static", filename="icons/icon-192.png"), "sizes": "192x192", "type": "image/png"},
            {"src": url_for("static", filename="icons/icon-512.png"), "sizes": "512x512", "type": "image/png"},
            {"src": url_for("static", filename="icons/icon-maskable-512.png"), "sizes": "512x512",
             "type": "image/png", "purpose": "maskable"},
        ],
    }
    resp = jsonify(data)
    resp.headers["Content-Type"] = "application/manifest+json"
    return resp


@bp.route("/offline")
def offline():
    return render_template("offline.html")
