"""Customer accounts: email + a password the customer chooses (waiters keep name + PIN from the admin)."""
from app import db, main, services


def test_create_account_then_log_in(client):
    r = client.post("/api/auth/signup", json={"email": " Customer1@Test.com ", "password": "hunter22", "name": "Customer1"})
    assert r.status_code == 200
    body = r.json()
    assert body["customer"] == {"id": 1, "name": "Customer1", "email": "customer1@test.com"}
    me = client.get("/api/me", headers={"Authorization": f"Bearer {body['token']}"})
    assert me.status_code == 200
    r = client.post("/api/auth/login", json={"email": "customer1@test.com", "password": "hunter22"})
    assert r.status_code == 200 and r.json()["token"] != body["token"]


def test_password_is_stored_hashed(client):
    client.post("/api/auth/signup", json={"email": "c2@test.com", "password": "my-secret-pw"})
    with db.tx() as conn:
        stored = conn.execute("SELECT password_hash FROM customers WHERE contact = 'c2@test.com'").fetchone()[0]
    assert stored.startswith("pbkdf2_sha256$200000$") and "my-secret-pw" not in stored
    assert services.check_password("my-secret-pw", stored) and not services.check_password("my-secret-pX", stored)


def test_name_defaults_to_the_email(client):
    r = client.post("/api/auth/signup", json={"email": "amy@test.com", "password": "abcdef"})
    assert r.json()["customer"]["name"] == "amy"


def test_wrong_password_and_unknown_email(client):
    client.post("/api/auth/signup", json={"email": "c3@test.com", "password": "rightpass"})
    for body in ({"email": "c3@test.com", "password": "wrongpass"}, {"email": "nobody@test.com", "password": "rightpass"}):
        r = client.post("/api/auth/login", json=body)
        assert r.status_code == 401 and r.json()["detail"] == "Wrong email or password."


def test_bad_signups(client):
    assert client.post("/api/auth/signup", json={"email": "not-an-email", "password": "abcdef"}).status_code == 400
    assert client.post("/api/auth/signup", json={"email": "0912345678", "password": "abcdef"}).status_code == 400
    assert client.post("/api/auth/signup", json={"email": "short@test.com", "password": "abc"}).status_code == 400
    client.post("/api/auth/signup", json={"email": "dup@test.com", "password": "abcdef"})
    r = client.post("/api/auth/signup", json={"email": "DUP@test.com", "password": "otherpw"})
    assert r.status_code == 409                                    # can't take over an existing account
    assert client.post("/api/auth/login", json={"email": "dup@test.com", "password": "otherpw"}).status_code == 401


def test_too_many_wrong_passwords(client):
    main._login_fails.clear()
    client.post("/api/auth/signup", json={"email": "c4@test.com", "password": "rightpass"})
    for _ in range(main.LOGIN_MAX_FAILS):
        assert client.post("/api/auth/login", json={"email": "c4@test.com", "password": "nope"}).status_code == 401
    r = client.post("/api/auth/login", json={"email": "c4@test.com", "password": "rightpass"})
    assert r.status_code == 429
    main._login_fails.clear()


def test_old_code_login_is_off(client):
    assert client.post("/api/auth/request-code", json={"contact": "c5@test.com"}).status_code == 410
    assert client.post("/api/auth/verify", json={"contact": "c5@test.com", "code": "123456"}).status_code == 410


def test_waiter_login_unchanged(client):
    from conftest import STAFF
    client.post("/api/staff/waiters", json={"name": "Waiter1", "pin": "1111"}, headers=STAFF)
    assert client.post("/api/waiter/login", json={"name": "Waiter1", "pin": "1111"}).status_code == 200
