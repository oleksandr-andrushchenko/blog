def is_transaction_conflict(error):
    response = getattr(error.__context__, "response", {}) or {}
    cancellations = response.get("CancellationReasons") or []
    if not all(isinstance(item, dict) for item in cancellations):
        return False
    reasons = {item.get("Code") for item in cancellations} - {None, "None"}
    return (response.get("Error", {}).get("Code") == "TransactionCanceledException"
            and bool(reasons) and reasons <= {"ConditionalCheckFailed", "TransactionConflict"})
