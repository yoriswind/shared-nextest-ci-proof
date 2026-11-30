pub fn startup_title() -> &'static str {
    ui::panel_title()
}

#[cfg(test)]
mod tests {
    use std::{thread, time::Duration};

    #[test]
    fn a_ordinary_startup() {
        thread::sleep(Duration::from_millis(180));
        assert_eq!(super::startup_title(), "Pressure");
    }

    // HOSTED_PROOF_INSERT_NEW_TEST

    #[test]
    fn z_related_pressure_range() {
        assert!((1..=10).contains(&ui::display_pressure()));
    }
}
