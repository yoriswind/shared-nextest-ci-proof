pub const DEFAULT_PRESSURE: u8 = 7;

pub fn pressure() -> u8 {
    DEFAULT_PRESSURE
}

#[cfg(test)]
mod tests {
    #[test]
    fn a_pressure_is_in_range() {
        assert!((1..=10).contains(&super::pressure()));
    }
}
