"""XP, levels, streaks and badges."""
import math
from datetime import date, timedelta

XP_REVIEW_CORRECT = 10
XP_REVIEW_AGAIN = 2
XP_QUIZ_CORRECT = 5
XP_QUIZ_PERFECT_BONUS = 25
XP_DECK_CREATED = 15


def level_for(xp):
    return int(math.sqrt(xp / 100)) + 1


def level_progress(xp):
    """Return (level, xp_into_level, xp_needed_for_next)."""
    lvl = level_for(xp)
    start = (lvl - 1) ** 2 * 100
    end = lvl ** 2 * 100
    return lvl, xp - start, end - start


def touch_streak(user, today=None):
    """Call whenever the user studies; keeps the daily streak up to date."""
    today = today or date.today()
    if user.last_study_date == today:
        return
    if user.last_study_date == today - timedelta(days=1):
        user.streak += 1
    else:
        user.streak = 1
    user.best_streak = max(user.best_streak, user.streak)
    user.last_study_date = today


def award(user, amount):
    user.xp += amount
    touch_streak(user)


BADGES = [
    # key, emoji, condition
    ("first_steps", "🌱", lambda u: u.cards_reviewed >= 1),
    ("reviewer_100", "📚", lambda u: u.cards_reviewed >= 100),
    ("reviewer_1000", "🏛️", lambda u: u.cards_reviewed >= 1000),
    ("streak_3", "🔥", lambda u: u.best_streak >= 3),
    ("streak_7", "⚡", lambda u: u.best_streak >= 7),
    ("streak_30", "👑", lambda u: u.best_streak >= 30),
    ("quiz_first", "🎯", lambda u: u.quizzes_taken >= 1),
    ("quiz_perfect", "💯", lambda u: u.perfect_quizzes >= 1),
    ("level_5", "🚀", lambda u: level_for(u.xp) >= 5),
]


def badges_for(user):
    return [(key, emoji, cond(user)) for key, emoji, cond in BADGES]
