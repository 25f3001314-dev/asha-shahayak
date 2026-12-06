"""Photo claims: a photographed monthly incentive form becomes a claim, after the ASHA says yes.

Modules: readers (photo to form fields), validation (engine 1, the checks), messages (engine 2,
what the ASHA is told), store (encrypted photo and result), service (the single entry point).
Off unless ASHA_PHOTO_CLAIMS_ENABLED is true. Nothing here records or implies a payment.
"""
