"""Live multiplayer quiz (like 'Gizmo Live' / Kahoot).

The host picks a deck and gets a 6-digit code. Friends join from any device (guests can join
with just a name). The host starts the game, everyone answers the same question at the same
time, and faster correct answers score more points.

State lives in the database and clients poll every second. That works on any host (including
several gunicorn workers) without WebSocket setup.
"""
import json
import random
import secrets
from datetime import datetime

from flask import Blueprint, render_template, request, redirect, url_for, flash, session, jsonify, abort
from flask_login import login_required, current_user

from .models import db, Deck, QuizQuestion, LiveGame, LivePlayer, LiveAnswer
from . import gamification as gm
from .i18n import translate

live_bp = Blueprint("live", __name__, url_prefix="/live")

MAX_POINTS, MIN_POINTS = 1000, 500


def t(key):
    return translate(key, session.get("lang", "ar"))


def new_code():
    while True:
        code = f"{random.randint(0, 999999):06d}"
        if not LiveGame.query.filter_by(code=code).first():
            return code


def game_or_404(code):
    return LiveGame.query.filter_by(code=code).first() or abort(404)


def my_player(game):
    token = session.get("live_tokens", {}).get(game.code)
    return LivePlayer.query.filter_by(game_id=game.id, token=token).first() if token else None


def is_host(game):
    return current_user.is_authenticated and current_user.id == game.host_id


def current_question(game):
    if 0 <= game.current_index < len(game.question_ids):
        return db.session.get(QuizQuestion, game.question_ids[game.current_index])
    return None


def time_left(game):
    if game.status != "question" or not game.question_started_at:
        return 0
    elapsed = (datetime.utcnow() - game.question_started_at).total_seconds()
    return max(0.0, game.seconds_per_q - elapsed)


def advance_if_needed(game):
    """Move from 'question' to 'reveal' when time is up or everyone has answered."""
    if game.status != "question":
        return
    answered = LiveAnswer.query.join(LivePlayer).filter(
        LivePlayer.game_id == game.id, LiveAnswer.question_index == game.current_index).count()
    if time_left(game) <= 0 or (game.players and answered >= len(game.players)):
        game.status = "reveal"
        db.session.commit()


def finish(game):
    game.status = "finished"
    for p in game.players:
        if p.user and not p.xp_awarded:
            gm.award(p.user, p.score // 50)  # 1 XP per 50 game points
            p.xp_awarded = True
    db.session.commit()


# ---------------- pages ----------------

@live_bp.route("/", methods=["GET", "POST"])
def join_page():
    if request.method == "POST":
        code = request.form.get("code", "").strip()
        if not LiveGame.query.filter_by(code=code).first():
            flash(t("live_bad_code"), "error")
        else:
            return redirect(url_for("live.join", code=code))
    return render_template("live_join.html")


@live_bp.route("/host/<int:deck_id>", methods=["POST"])
@login_required
def host(deck_id):
    deck = db.session.get(Deck, deck_id) or abort(404)
    if not deck.is_public and deck.user_id != current_user.id:
        abort(403)
    qids = [q.id for q in deck.questions]
    if not qids:
        flash(t("no_questions"), "error")
        return redirect(url_for("main.deck_view", deck_id=deck.id))
    random.shuffle(qids)
    try:
        secs = min(max(int(request.form.get("seconds", 20)), 5), 60)
    except ValueError:
        secs = 20
    game = LiveGame(code=new_code(), host_id=current_user.id, deck_id=deck.id,
                    question_ids_json=json.dumps(qids[:20]), seconds_per_q=secs)
    db.session.add(game)
    db.session.commit()
    return redirect(url_for("live.host_view", code=game.code))


@live_bp.route("/<code>/host")
@login_required
def host_view(code):
    game = game_or_404(code)
    if not is_host(game):
        abort(403)
    join_url = url_for("live.join", code=code, _external=True)
    return render_template("live_host.html", game=game, join_url=join_url)


@live_bp.route("/<code>", methods=["GET", "POST"])
def join(code):
    game = game_or_404(code)
    if my_player(game):
        return redirect(url_for("live.play", code=code))
    if request.method == "POST":
        name = request.form.get("name", "").strip()[:30] or (current_user.username if current_user.is_authenticated else "")
        if not name:
            flash(t("live_need_name"), "error")
        elif game.status == "finished":
            flash(t("live_over"), "error")
        else:
            if LivePlayer.query.filter_by(game_id=game.id, name=name).first():
                name = f"{name} {random.randint(2, 99)}"
            p = LivePlayer(game_id=game.id, name=name, token=secrets.token_hex(16),
                           user_id=current_user.id if current_user.is_authenticated else None)
            db.session.add(p)
            db.session.commit()
            tokens = session.get("live_tokens", {})
            tokens[code] = p.token
            session["live_tokens"] = tokens
            return redirect(url_for("live.play", code=code))
    return render_template("live_join.html", game=game)


@live_bp.route("/<code>/play")
def play(code):
    game = game_or_404(code)
    if not my_player(game):
        return redirect(url_for("live.join", code=code))
    return render_template("live_play.html", game=game)


# ---------------- API ----------------

@live_bp.route("/<code>/state")
def state(code):
    game = game_or_404(code)
    advance_if_needed(game)
    me = my_player(game)
    q = current_question(game)
    players = sorted(game.players, key=lambda p: -p.score)
    data = {
        "status": game.status,
        "index": game.current_index,
        "total": len(game.question_ids),
        "seconds": game.seconds_per_q,
        "time_left": round(time_left(game), 1),
        "players": [{"name": p.name, "score": p.score} for p in players],
        "is_host": is_host(game),
    }
    if q and game.status in ("question", "reveal"):
        data["question"] = {"text": q.question, "options": q.options}
        answers = LiveAnswer.query.join(LivePlayer).filter(
            LivePlayer.game_id == game.id, LiveAnswer.question_index == game.current_index).all()
        data["answered"] = len(answers)
        if game.status == "reveal":
            data["correct_index"] = q.answer_index
            counts = [0] * len(q.options)
            for a in answers:
                if 0 <= a.choice < len(counts):
                    counts[a.choice] += 1
            data["counts"] = counts
    if me:
        a = LiveAnswer.query.filter_by(player_id=me.id, question_index=game.current_index).first()
        data["me"] = {"name": me.name, "score": me.score,
                      "rank": [p.id for p in players].index(me.id) + 1,
                      "answered": a is not None,
                      "choice": a.choice if a else None,
                      "correct": a.correct if (a and game.status == "reveal") else None,
                      "points": a.points if (a and game.status == "reveal") else None}
    return jsonify(data)


@live_bp.route("/<code>/answer", methods=["POST"])
def answer(code):
    game = game_or_404(code)
    advance_if_needed(game)
    me = my_player(game) or abort(403)
    if game.status != "question":
        return jsonify(ok=False, reason="closed")
    if LiveAnswer.query.filter_by(player_id=me.id, question_index=game.current_index).first():
        return jsonify(ok=False, reason="already")
    q = current_question(game)
    choice = int(request.get_json(force=True).get("choice", -1))
    correct = choice == q.answer_index
    points = 0
    if correct:
        frac = time_left(game) / game.seconds_per_q
        points = int(MIN_POINTS + (MAX_POINTS - MIN_POINTS) * frac)
    db.session.add(LiveAnswer(player_id=me.id, question_index=game.current_index,
                              choice=choice, correct=correct, points=points))
    me.score += points
    db.session.commit()
    return jsonify(ok=True)


@live_bp.route("/<code>/control", methods=["POST"])
@login_required
def control(code):
    game = game_or_404(code)
    if not is_host(game):
        abort(403)
    action = request.get_json(force=True).get("action")
    if action == "next":
        if game.status == "question":
            game.status = "reveal"  # skip the timer
        elif game.current_index + 1 >= len(game.question_ids):
            finish(game)
            return jsonify(ok=True)
        else:
            game.current_index += 1
            game.status = "question"
            game.question_started_at = datetime.utcnow()
    elif action == "end":
        finish(game)
        return jsonify(ok=True)
    db.session.commit()
    return jsonify(ok=True)
