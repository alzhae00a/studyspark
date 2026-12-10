"""Spaced repetition based on SM-2 (the algorithm family behind 'Memorise' modes)."""
from datetime import date, timedelta

# Button -> SM-2 quality grade
GRADES = {"again": 1, "hard": 3, "good": 4, "easy": 5}


def schedule(review, button, today=None):
    """Update a Review row in place according to the pressed button."""
    today = today or date.today()
    q = GRADES[button]

    if q < 3:
        # Forgot: start over and show the card again in this session
        review.repetitions = 0
        review.interval = 0
    else:
        if review.repetitions == 0:
            review.interval = 4 if q == 5 else 1
        elif review.repetitions == 1:
            review.interval = {3: 2, 4: 3, 5: 6}[q]
        else:
            factor = {3: 0.8, 4: 1.0, 5: 1.3}[q]
            review.interval = max(review.interval + 1, round(review.interval * review.ease * factor))
        review.repetitions += 1

    review.ease = max(1.3, review.ease + (0.1 - (5 - q) * (0.08 + (5 - q) * 0.02)))
    review.due_date = today + timedelta(days=review.interval)
    return review
