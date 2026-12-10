"""Database models: users, decks, flashcards, review state (SRS), quizzes."""
import json
from datetime import datetime, date

from flask_login import UserMixin
from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import generate_password_hash, check_password_hash

db = SQLAlchemy()


class User(UserMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(40), unique=True, nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False)
    password_hash = db.Column(db.String(256), nullable=False)
    xp = db.Column(db.Integer, default=0, nullable=False)
    streak = db.Column(db.Integer, default=0, nullable=False)
    best_streak = db.Column(db.Integer, default=0, nullable=False)
    last_study_date = db.Column(db.Date, nullable=True)
    cards_reviewed = db.Column(db.Integer, default=0, nullable=False)
    quizzes_taken = db.Column(db.Integer, default=0, nullable=False)
    perfect_quizzes = db.Column(db.Integer, default=0, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    # optional daily AI usage cap (set AI_DAILY_LIMIT in .env; 0 = unlimited)
    ai_uses_today = db.Column(db.Integer, default=0, nullable=False)
    ai_uses_date = db.Column(db.Date, nullable=True)

    decks = db.relationship("Deck", backref="owner", lazy=True, cascade="all, delete-orphan")

    def set_password(self, pw):
        self.password_hash = generate_password_hash(pw)

    def check_password(self, pw):
        return check_password_hash(self.password_hash, pw)


class Deck(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    title = db.Column(db.String(200), nullable=False)
    description = db.Column(db.Text, default="")
    language = db.Column(db.String(5), default="ar")
    is_public = db.Column(db.Boolean, default=False)
    share_token = db.Column(db.String(32), nullable=True, index=True)  # private "anyone with the link" sharing
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    cards = db.relationship("Card", backref="deck", lazy=True, cascade="all, delete-orphan")
    questions = db.relationship("QuizQuestion", backref="deck", lazy=True, cascade="all, delete-orphan")


class Card(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    deck_id = db.Column(db.Integer, db.ForeignKey("deck.id"), nullable=False)
    front = db.Column(db.Text, nullable=False)
    back = db.Column(db.Text, nullable=False)

    reviews = db.relationship("Review", backref="card", lazy=True, cascade="all, delete-orphan")


class Review(db.Model):
    """Per-user spaced-repetition state for one card (SM-2)."""
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    card_id = db.Column(db.Integer, db.ForeignKey("card.id"), nullable=False)
    ease = db.Column(db.Float, default=2.5, nullable=False)
    interval = db.Column(db.Integer, default=0, nullable=False)  # days
    repetitions = db.Column(db.Integer, default=0, nullable=False)
    due_date = db.Column(db.Date, default=date.today, nullable=False)
    last_reviewed = db.Column(db.DateTime, nullable=True)

    __table_args__ = (db.UniqueConstraint("user_id", "card_id"),)


class QuizQuestion(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    deck_id = db.Column(db.Integer, db.ForeignKey("deck.id"), nullable=False)
    question = db.Column(db.Text, nullable=False)
    options_json = db.Column(db.Text, nullable=False)
    answer_index = db.Column(db.Integer, nullable=False)
    explanation = db.Column(db.Text, default="")

    @property
    def options(self):
        return json.loads(self.options_json)


class QuizAttempt(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    deck_id = db.Column(db.Integer, db.ForeignKey("deck.id"), nullable=False)
    score = db.Column(db.Integer, nullable=False)
    total = db.Column(db.Integer, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


# ---------------- Live multiplayer quiz ----------------

class LiveGame(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(8), unique=True, nullable=False)
    host_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    deck_id = db.Column(db.Integer, db.ForeignKey("deck.id"), nullable=False)
    status = db.Column(db.String(12), default="lobby", nullable=False)  # lobby / question / reveal / finished
    question_ids_json = db.Column(db.Text, nullable=False)
    current_index = db.Column(db.Integer, default=-1, nullable=False)
    seconds_per_q = db.Column(db.Integer, default=20, nullable=False)
    question_started_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    deck = db.relationship("Deck")
    players = db.relationship("LivePlayer", backref="game", lazy=True, cascade="all, delete-orphan")

    @property
    def question_ids(self):
        return json.loads(self.question_ids_json)


class LivePlayer(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    game_id = db.Column(db.Integer, db.ForeignKey("live_game.id"), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
    name = db.Column(db.String(30), nullable=False)
    token = db.Column(db.String(40), unique=True, nullable=False)
    score = db.Column(db.Integer, default=0, nullable=False)
    xp_awarded = db.Column(db.Boolean, default=False, nullable=False)

    user = db.relationship("User")

    answers = db.relationship("LiveAnswer", backref="player", lazy=True, cascade="all, delete-orphan")


class LiveAnswer(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    player_id = db.Column(db.Integer, db.ForeignKey("live_player.id"), nullable=False)
    question_index = db.Column(db.Integer, nullable=False)
    choice = db.Column(db.Integer, nullable=False)
    correct = db.Column(db.Boolean, nullable=False)
    points = db.Column(db.Integer, default=0, nullable=False)

    __table_args__ = (db.UniqueConstraint("player_id", "question_index"),)
