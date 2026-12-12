import json
from dataclasses import dataclass

from basic_dtos import BaseDTO


@dataclass(slots=True)
class TopicSubscriptionDTO(BaseDTO):
    topics: list[str]

    def __post_init__(self):
        from shared_utils import sanitize_topics

        if isinstance(self.topics, str):
            try:
                self.topics = json.loads(self.topics)
            except json.JSONDecodeError:
                self.topics = [topic.strip() for topic in self.topics.split(",") if topic.strip()]

        self.topics = sorted(set(sanitize_topics(self.topics)))
        if not 1 <= len(self.topics) <= 3:
            raise ValueError("topic subscriptions must contain between 1 and 3 topics")
        if any(not 2 <= len(topic) <= 40 for topic in self.topics):
            raise ValueError("each topic must contain between 2 and 40 characters")


@dataclass(slots=True)
class TopicSubscription:
    id: str
    user_id: str
    topics: list[str]
    created_at: int

    @property
    def key(self) -> str:
        return "#".join(self.topics)
