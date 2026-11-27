"""Random profile generator: password, full name, age."""
from __future__ import annotations

import random
import secrets
import string


# First names + last names — pool đủ rộng, common names US/EU
_FIRST_NAMES = (
    "Aaron", "Adam", "Alex", "Alexander", "Andrew", "Anthony", "Asher", "Austin",
    "Benjamin", "Blake", "Brandon", "Brian", "Caleb", "Cameron", "Carter", "Charles",
    "Christian", "Christopher", "Cody", "Cole", "Colton", "Connor", "Daniel", "David",
    "Dean", "Dominic", "Dylan", "Easton", "Edward", "Elijah", "Eric", "Ethan",
    "Evan", "Felix", "Gabriel", "Gavin", "George", "Grayson", "Henry", "Hudson",
    "Hunter", "Ian", "Isaac", "Isaiah", "Jack", "Jackson", "Jacob", "James",
    "Jason", "Jeremy", "Joel", "John", "Jonathan", "Jordan", "Joseph", "Joshua",
    "Julian", "Justin", "Kevin", "Kyle", "Landon", "Leo", "Levi", "Liam",
    "Logan", "Lucas", "Luke", "Mark", "Matthew", "Max", "Mason", "Michael",
    "Miles", "Nathan", "Nicholas", "Noah", "Oliver", "Owen", "Parker", "Patrick",
    "Paul", "Peter", "Philip", "Quinn", "Reid", "Robert", "Ryan", "Samuel",
    "Sean", "Sebastian", "Simon", "Steven", "Thomas", "Timothy", "Tyler", "Vincent",
    "Wesley", "William", "Wyatt", "Xavier", "Zachary", "Zane",
    "Ava", "Amelia", "Aria", "Aurora", "Avery", "Bella", "Brooklyn", "Camila",
    "Charlotte", "Chloe", "Claire", "Eleanor", "Elena", "Eliana", "Elizabeth",
    "Ella", "Ellie", "Emily", "Emma", "Evelyn", "Gianna", "Grace", "Hannah",
    "Harper", "Hazel", "Isabella", "Isla", "Ivy", "Julia", "Kennedy", "Layla",
    "Leah", "Lila", "Lily", "Lucy", "Luna", "Madison", "Mia", "Mila",
    "Naomi", "Natalie", "Nora", "Olivia", "Penelope", "Riley", "Ruby", "Sadie",
    "Sarah", "Savannah", "Scarlett", "Sofia", "Sophia", "Stella", "Valentina",
    "Victoria", "Violet", "Willow", "Zoe",
)

_LAST_NAMES = (
    "Adams", "Allen", "Anderson", "Bailey", "Baker", "Barnes", "Bell", "Bennett",
    "Brooks", "Brown", "Bryant", "Butler", "Campbell", "Carter", "Clark", "Coleman",
    "Collins", "Cook", "Cooper", "Cox", "Davis", "Diaz", "Edwards", "Evans",
    "Fisher", "Flores", "Foster", "Garcia", "Gomez", "Gonzalez", "Gray", "Green",
    "Griffin", "Hall", "Harris", "Hayes", "Henderson", "Hernandez", "Hill", "Howard",
    "Hughes", "Jackson", "James", "Jenkins", "Johnson", "Jones", "Kelly", "King",
    "Lee", "Lewis", "Long", "Lopez", "Martin", "Martinez", "Miller", "Mitchell",
    "Moore", "Morgan", "Morris", "Murphy", "Nelson", "Nguyen", "Parker", "Perez",
    "Perry", "Peterson", "Phillips", "Powell", "Price", "Ramirez", "Reed", "Reyes",
    "Richardson", "Rivera", "Roberts", "Robinson", "Rodriguez", "Rogers", "Ross",
    "Russell", "Sanchez", "Sanders", "Scott", "Simmons", "Smith", "Stewart", "Sullivan",
    "Taylor", "Thomas", "Thompson", "Torres", "Turner", "Walker", "Ward", "Watson",
    "White", "Williams", "Wilson", "Wood", "Wright", "Young",
)


def random_full_name() -> str:
    """Random first + last name (Title Case)."""
    return f"{secrets.choice(_FIRST_NAMES)} {secrets.choice(_LAST_NAMES)}"


def random_age(*, low: int = 19, high: int = 30) -> int:
    """Random age trong khoảng [low, high]."""
    return secrets.randbelow(high - low + 1) + low


def random_password(*, length: int = 12) -> str:
    """Random password 12 ký tự:
        - Bắt đầu bằng 1 chữ HOA.
        - Có chữ thường + số.
        - Kết thúc bằng @ hoặc # (ký tự ngẫu nhiên trong "@#").

    Format: [A-Z][a-z0-9]*8 + 1 chữ + 1 số + [@#]
    Tổng 12 ký tự.
    """
    if length < 4:
        raise ValueError("password length tối thiểu là 4")

    upper = secrets.choice(string.ascii_uppercase)
    end = secrets.choice("@#")

    # Phần giữa (length - 2) ký tự — đảm bảo có ít nhất 1 lower + 1 digit
    middle_len = length - 2
    if middle_len < 2:
        middle = secrets.choice(string.ascii_lowercase) + secrets.choice(string.digits)
    else:
        # Lấy 1 lower + 1 digit + (middle_len - 2) ký tự random từ alphanumeric
        chars = [
            secrets.choice(string.ascii_lowercase),
            secrets.choice(string.digits),
        ]
        pool = string.ascii_lowercase + string.digits
        chars.extend(secrets.choice(pool) for _ in range(middle_len - 2))
        # Shuffle phần middle để vị trí lower/digit không cố định
        random.shuffle(chars)
        middle = "".join(chars)

    return f"{upper}{middle}{end}"


def random_profile() -> dict:
    """Combo random: name + age + password + birthdate (compute từ age)."""
    from datetime import datetime
    age = random_age()
    name = random_full_name()
    password = random_password()
    today = datetime.utcnow()
    birth_year = today.year - age
    # Chọn ngày random trong năm để tránh trùng
    month = secrets.randbelow(12) + 1
    day = secrets.randbelow(28) + 1
    return {
        "name": name,
        "age": age,
        "password": password,
        "birthdate": f"{birth_year:04d}-{month:02d}-{day:02d}",
    }


# ─────────────────────────────────────────────────────────────────────
# India profile / billing generator
# ─────────────────────────────────────────────────────────────────────

# Tên Ấn Độ phổ biến (mix nam/nữ) — dùng cho profile + billing name.
_IN_FIRST_NAMES = (
    "Aarav", "Aditya", "Arjun", "Ayaan", "Dhruv", "Ishaan", "Kabir", "Karan",
    "Krishna", "Reyansh", "Rohan", "Rudra", "Sai", "Shaurya", "Vihaan", "Vivaan",
    "Aanya", "Aadhya", "Ananya", "Anika", "Diya", "Ira", "Kavya", "Myra",
    "Navya", "Neha", "Pari", "Pooja", "Priya", "Riya", "Saanvi", "Tara",
)

_IN_LAST_NAMES = (
    "Sharma", "Verma", "Gupta", "Singh", "Kumar", "Patel", "Reddy", "Nair",
    "Iyer", "Rao", "Das", "Bose", "Chopra", "Mehta", "Jain", "Shah",
    "Agarwal", "Pillai", "Menon", "Banerjee", "Chatterjee", "Mukherjee",
    "Desai", "Kapoor", "Malhotra", "Joshi", "Saxena", "Bhat", "Nayak", "Sinha",
)

# Verified 6-digit Indian PIN address catalog (city, state, state_code, postal_code, localities)
_IN_VERIFIED_ADDRESSES: tuple[tuple[str, str, str, str, tuple[str, ...]], ...] = (
    ("New Delhi", "Delhi", "DL", "110001", ("Connaught Place", "Janpath", "Parliament Street", "Barakhamba Road")),
    ("New Delhi", "Delhi", "DL", "110005", ("Karol Bagh", "Bank Street", "Desh Bandhu Gupta Road", "Sat Nagar")),
    ("New Delhi", "Delhi", "DL", "110017", ("Saket", "Malviya Nagar", "Panchsheel Enclave", "Pushp Vihar")),
    ("New Delhi", "Delhi", "DL", "110024", ("Lajpat Nagar", "Defence Colony", "Amar Colony")),
    ("New Delhi", "Delhi", "DL", "110027", ("Rajouri Garden", "Subhash Nagar", "Tagore Garden")),
    ("New Delhi", "Delhi", "DL", "110034", ("Pitampura", "Saraswati Vihar", "Rani Bagh")),
    ("Mumbai", "Maharashtra", "MH", "400001", ("Fort", "Nariman Point", "Dadabhai Naoroji Road")),
    ("Mumbai", "Maharashtra", "MH", "400020", ("Marine Drive", "Churchgate", "Veer Nariman Road")),
    ("Mumbai", "Maharashtra", "MH", "400050", ("Bandra West", "Linking Road", "Hill Road")),
    ("Mumbai", "Maharashtra", "MH", "400053", ("Andheri West", "Lokhandwala Complex", "Veera Desai Road")),
    ("Mumbai", "Maharashtra", "MH", "400076", ("Powai", "Hiranandani Gardens", "Chandivali")),
    ("Bengaluru", "Karnataka", "KA", "560001", ("MG Road", "Brigade Road", "Church Street")),
    ("Bengaluru", "Karnataka", "KA", "560034", ("Koramangala", "80 Feet Road", "Jakkasandra")),
    ("Bengaluru", "Karnataka", "KA", "560038", ("Indiranagar", "100 Feet Road", "HAL 2nd Stage")),
    ("Bengaluru", "Karnataka", "KA", "560066", ("Whitefield", "ITPL Main Road", "Brookefield")),
    ("Chennai", "Tamil Nadu", "TN", "600002", ("Anna Salai", "Mount Road", "Chintadripet")),
    ("Chennai", "Tamil Nadu", "TN", "600017", ("T Nagar", "Usman Road", "Pondy Bazaar")),
    ("Chennai", "Tamil Nadu", "TN", "600020", ("Adyar", "Sardar Patel Road", "Gandhi Nagar")),
    ("Hyderabad", "Telangana", "TS", "500033", ("Jubilee Hills", "Road No 36", "Film Nagar")),
    ("Hyderabad", "Telangana", "TS", "500034", ("Banjara Hills", "Road No 12", "Punjagutta")),
    ("Hyderabad", "Telangana", "TS", "500081", ("Madhapur", "HITEC City", "Image Gardens Road")),
    ("Kolkata", "West Bengal", "WB", "700016", ("Park Street", "Camac Street", "Mirza Ghalib Street")),
    ("Kolkata", "West Bengal", "WB", "700064", ("Salt Lake", "Bidhannagar Sector 1", "City Centre")),
    ("Pune", "Maharashtra", "MH", "411001", ("MG Road Camp", "Koregaon Park", "Bund Garden Road")),
    ("Pune", "Maharashtra", "MH", "411038", ("Kothrud", "Karve Road", "Paud Road")),
    ("Ahmedabad", "Gujarat", "GJ", "380009", ("Ashram Road", "Navrangpura", "CG Road")),
    ("Ahmedabad", "Gujarat", "GJ", "380015", ("Satellite", "Prahlad Nagar", "SG Highway")),
    ("Jaipur", "Rajasthan", "RJ", "302001", ("MI Road", "C Scheme", "Sansar Chandra Road")),
    ("Lucknow", "Uttar Pradesh", "UP", "226001", ("Hazratganj", "MG Marg", "Lalbagh")),
    ("Lucknow", "Uttar Pradesh", "UP", "226010", ("Gomti Nagar", "Vibhuti Khand", "Patrakarpuram")),
    ("Gurugram", "Haryana", "HR", "122001", ("Civil Lines", "Sector 14", "Old Railway Road")),
    ("Gurugram", "Haryana", "HR", "122002", ("MG Road", "DLF Phase 2", "Cyber City")),
    ("Noida", "Uttar Pradesh", "UP", "201301", ("Sector 18", "Sector 15", "Atta Market")),
)


def random_india_phone() -> str:
    """Số di động Ấn Độ hợp lệ: +91 + 10 chữ số, bắt đầu 6-9."""
    first = secrets.choice("6789")
    rest = "".join(secrets.choice(string.digits) for _ in range(9))
    return f"+91{first}{rest}"


def random_india_profile(*, city_hint: str = "", region_hint: str = "") -> dict:
    """Profile + billing Ấn Độ đầy đủ để điền form (name, phone, address...)."""
    from datetime import datetime, timezone

    first = secrets.choice(_IN_FIRST_NAMES)
    last = secrets.choice(_IN_LAST_NAMES)
    age = random_age()
    today = datetime.now(timezone.utc)
    birth_year = today.year - age
    month = secrets.randbelow(12) + 1
    day = secrets.randbelow(28) + 1

    candidates = list(_IN_VERIFIED_ADDRESSES)
    c_hint = (city_hint or "").strip().lower()
    r_hint = (region_hint or "").strip().lower()
    if c_hint:
        city_matched = [
            row for row in candidates
            if c_hint in row[0].lower() or row[0].lower() in c_hint
        ]
        if city_matched:
            candidates = city_matched
    elif r_hint:
        region_matched = [
            row for row in candidates
            if r_hint == row[2].lower() or r_hint in row[1].lower() or row[1].lower() in r_hint
        ]
        if region_matched:
            candidates = region_matched

    city, state, state_code, postal_code, localities = secrets.choice(candidates)
    house_no = secrets.randbelow(450) + 1
    locality = secrets.choice(localities)

    return {
        "name": f"{first} {last}",
        "first_name": first,
        "last_name": last,
        "age": age,
        "password": random_password(),
        "birthdate": f"{birth_year:04d}-{month:02d}-{day:02d}",
        "phone": random_india_phone(),
        "address_line1": f"{house_no}, {locality}",
        "city": city,
        "state": state,
        "state_code": state_code,
        "postal_code": postal_code,
        "country": "India",
        "country_code": "IN",
    }
