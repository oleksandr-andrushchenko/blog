"""Static destinations shared by web metadata and sitemap generation."""


def is_homepage_indexable() -> bool:
    return True


def is_contacts_indexable() -> bool:
    return True


def is_policy_indexable() -> bool:
    return True


def is_rules_indexable() -> bool:
    return True


def is_terms_indexable() -> bool:
    return True


def is_earn_indexable() -> bool:
    return True


def is_account_deletion_indexable() -> bool:
    return False
