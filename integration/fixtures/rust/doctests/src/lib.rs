//! A throwaway crate whose only test is a doctest.

/// Return the sum of left and right.
///
/// ```
/// assert_eq!(demo_crate::add(2, 2), 4);
/// ```
pub fn add(left: u64, right: u64) -> u64 {
    left + right
}
