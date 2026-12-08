//! A throwaway crate.

/// Return the sum of left and right.
pub fn add(left: u64, right: u64) -> u64 {
    left + right
}

/// Exists to be too complex.
pub fn branchy(a: i32, b: i32) -> i32 {
    if a > 0 {
        if b > 0 {
            return 1;
        }
    }
    0
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn it_works() {
        let result = add(2, 2);
        assert_eq!(result, 4);
    }
}
