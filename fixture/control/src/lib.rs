#[cfg(test)]
mod tests {
    #[test]
    fn a_unaffected_control() {
        assert_eq!("control".len(), 7);
    }

    #[test]
    #[ignore = "hosted proof ignored-case control"]
    fn z_ignored_control() {
        panic!("ignored control executed");
    }
}
