// The scan passes some `include!` calls, since the compiler it was written
// against has no such macro. This file has one. If this test turns red, the
// compiler has changed what it says to it: read what it does now, and then
// includes_other in tools/scan.
fn main() {
    include!("probe.txt");
}
