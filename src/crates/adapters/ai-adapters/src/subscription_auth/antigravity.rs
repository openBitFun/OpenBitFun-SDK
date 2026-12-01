//! Legacy account display metadata for the retired Antigravity provider.
//!
//! Login, refresh, and inference are refused by the shared retirement gates.
//! Keep these suggested fields stable when reading existing account records.

pub(crate) fn suggested() -> (&'static str, &'static str, &'static str) {
    (
        "gemini-code-assist",
        crate::providers::gemini::code_assist::ANTIGRAVITY_DAILY_BASE,
        "gemini-3-pro-high",
    )
}
