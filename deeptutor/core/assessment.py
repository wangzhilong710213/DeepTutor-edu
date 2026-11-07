"""Assessment values shared by producers, persistence, and the HTTP API.

Local extension (edu): ``DEFAULT_ASSESSMENT_RESULT`` is the value every
legacy / never-graded row reports. Using an explicit default keeps old
database rows honest — they were never "incorrect", they were simply not
graded by anything that knows how to judge a subjective answer.
"""

from typing import Literal, get_args

AssessmentSource = Literal[
    "deep_question", "mastery_path", "immersive_reading", "book", "partner_chat", "import"
]
QuestionOriginType = Literal["conversation", "external_import", "document_analysis"]
AssessmentType = Literal["quiz", "focus_check", "qualitative", "review"]
AssessmentResult = Literal["correct", "incorrect", "partial", "ungraded", "voided"]

ASSESSMENT_SOURCES = frozenset(get_args(AssessmentSource))
QUESTION_ORIGIN_TYPES = frozenset(get_args(QuestionOriginType))
ASSESSMENT_TYPES = frozenset(get_args(AssessmentType))
ASSESSMENT_RESULTS = frozenset(get_args(AssessmentResult))

#: The value every legacy / never-graded row reports.
DEFAULT_ASSESSMENT_RESULT: str = "ungraded"
