const PANEL_TITLE: &str = include_str!("../../docs/panel-title.txt");

#[path = "../../shared/panel_layout.rs"]
mod panel_layout;

pub fn display_pressure() -> u8 {
    brush::pressure()
}

pub fn panel_dimensions() -> (u8, u8) {
    panel_layout::DIMENSIONS
}

pub fn panel_title() -> &'static str {
    PANEL_TITLE.trim()
}

#[cfg(test)]
mod tests {
    use std::{thread, time::Duration};

    #[test]
    fn a_ordinary_panel_layout() {
        thread::sleep(Duration::from_millis(220));
        assert_eq!(super::panel_dimensions(), (8, 4));
        assert_eq!(super::panel_title(), "Pressure");
    }

    #[test]
    fn m_fixed_input_safety() {
        assert!(super::display_pressure().checked_add(1).is_some());
    }

    // HOSTED_PROOF_INSERT_NEW_TEST

    #[test]
    fn z_related_pressure_contract() {
        assert_eq!(super::display_pressure(), 7);
    }
}
