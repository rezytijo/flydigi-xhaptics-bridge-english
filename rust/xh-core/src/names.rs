//! Controller display names (port of toolkit/devnames.py `compose`).
//! Brand from the device, else the vendor table; "Microsoft Gamepad" only when
//! nothing names a brand or product.

pub fn vendor(vid: u16) -> Option<&'static str> {
    Some(match vid {
        0x045E => "Microsoft",
        0x054C => "Sony",
        0x057E => "Nintendo",
        0x37D7 | 0x04B4 => "Flydigi",
        0x2DC8 => "8BitDo",
        0x0E6F => "PDP",
        0x24C6 | 0x20D6 => "PowerA",
        0x0F0D => "HORI",
        0x1532 => "Razer",
        0x046D => "Logitech",
        0x2563 | 0x20BC => "ShanWan",
        0x0079 => "DragonRise",
        0x3537 => "GameSir",
        0x413D => "Black Shark",
        0x0738 => "Mad Catz",
        0x044F => "Thrustmaster",
        0x146B => "Nacon",
        0x1BAD => "Harmonix",
        0x12AB => "Honey Bee",
        0x11C0 => "Betop",
        _ => return None,
    })
}

const GENERIC_BRANDS: &[&str] = &[
    "", "generic", "unknown", "n/a", "na", "none", "usb", "hid", "controller", "gamepad", "game pad", "joystick",
    "microsoft xbox 360 controller",
];
const GENERIC_PRODUCTS: &[&str] = &[
    "", "controller", "game controller", "gamecontroller", "gamepad", "game pad", "joystick", "usb gamepad",
    "usb joystick", "usb input device", "hid-compliant game controller", "controller (xbox 360 for windows)",
    "xbox 360 controller", "xbox 360 controller for windows", "xinput controller", "xinput compatible controller",
    "xinput compatible hid controller", "wireless controller",
];
const SUFFIXES: &[&str] = &[
    "co., ltd.", "co.,ltd.", "co., ltd", "co.,ltd", "co. ltd", "co ltd", "ltd.", "ltd", "inc.", "inc", "corp.",
    "corp", "corporation", "limited", "llc", "gmbh", "technologies", "technology", "tech.", "tech",
    "electronics", "electronic", "international", "trading",
];

fn squash(s: &str) -> String {
    s.split_whitespace().collect::<Vec<_>>().join(" ")
}

pub fn clean_brand(s: &str) -> String {
    let mut t = s.replace(['\u{a9}', '\u{ae}', '\u{2122}', '\0'], " ");
    for m in ["(c)", "(C)", "(r)", "(R)"] {
        t = t.replace(m, " ");
    }
    let mut t = squash(&t);
    loop {
        let low = t.to_lowercase();
        let Some(suf) = SUFFIXES.iter().find(|x| low.ends_with(*x) && (low.len() == x.len() || {
            let b = low.as_bytes()[low.len() - x.len() - 1];
            b == b' ' || b == b','
        })) else {
            break;
        };
        t = t[..t.len() - suf.len()].trim_end_matches([' ', ',', '.', '-', '_']).to_string();
    }
    let t = t.trim_matches([' ', '.', ',', '-', '_']).to_string();
    let low = t.to_lowercase();
    if GENERIC_BRANDS.contains(&low.as_str()) || low.starts_with("(standard") || low.starts_with("standard") {
        return String::new();
    }
    if low.contains("microsoft") {
        return "Microsoft".into();
    }
    t
}

pub fn clean_product(s: &str) -> String {
    let t = squash(&s.replace('\0', " "));
    if GENERIC_PRODUCTS.contains(&t.to_lowercase().as_str()) {
        String::new()
    } else {
        t
    }
}

pub fn compose(brand: &str, product: &str, vid: Option<u16>) -> String {
    let mut brand = clean_brand(brand);
    if brand.is_empty() {
        brand = vid.and_then(vendor).unwrap_or("").to_string();
    }
    let product = clean_product(product);
    if !product.is_empty() && !brand.is_empty() && product.to_lowercase().contains(&brand.to_lowercase()) {
        return product;
    }
    match (brand.is_empty(), product.is_empty()) {
        (false, false) => format!("{brand} {product}"),
        (true, false) => product,
        (false, true) if brand != "Microsoft" => format!("{brand} Gamepad"),
        _ => "Microsoft Gamepad".into(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn same_results_as_python() {
        assert_eq!(compose("FANTECH", "WGP13", Some(0x1234)), "FANTECH WGP13");
        assert_eq!(compose("GuliKit", "GuliKit KingKong 2 Pro", Some(1)), "GuliKit KingKong 2 Pro");
        assert_eq!(compose("Rexus Co., Ltd.", "Gladius GX200", Some(1)), "Rexus Gladius GX200");
        assert_eq!(compose("", "", Some(0x2DC8)), "8BitDo Gamepad");
        assert_eq!(compose("", "Xbox Wireless Controller", Some(0x045E)), "Microsoft Xbox Wireless Controller");
        assert_eq!(compose("Gamepad", "Controller", Some(0x045E)), "Microsoft Gamepad");
        assert_eq!(compose("\u{a9}Microsoft Corporation", "Controller (XBOX 360 For Windows)", Some(0x045E)), "Microsoft Gamepad");
        assert_eq!(compose("", "", None), "Microsoft Gamepad");
        assert_eq!(compose("", "", Some(0xFFFF)), "Microsoft Gamepad");
    }
}
