"""
The site without an open port (docs/cloudflare_tunnel.md): the script that sets the tunnel up, run with stand-ins for Docker and curl;
the firewall that closes the ports; and the site behind a tunnel, where every visitor comes from the same address of this server.
"""
import re
import stat
from pathlib import Path
from unittest import mock

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from django.test import Client, RequestFactory, SimpleTestCase
from django.urls import reverse

from . import access, views
from .test_backup_script import JobOnTheServerCase
from .testing import PageBehaviourCase

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = (ROOT / "docker-compose.tunnel.yml").read_text(encoding="utf-8")
TUNNEL = "11111111-2222-3333-4444-555555555555"
LIVE, STAGING = "barkandambrosiagallery.org", "staging.barkandambrosiagallery.org"

# Both remember in the folder $S what was done. A file there says how things are: "down", "old site", ...
DOCKER = """
FOLDER="$(sed -n 's|.*-v \\([^ ]*\\):/home/nonroot/.cloudflared .*|\\1|p' <<<"$*")"
case "$*" in
  "network inspect "*) [ ! -e "$S/no site" ] ;;
  *" tunnel login") echo "https://dash.cloudflare.com/argotunnel"; echo made-up > "$FOLDER/cert.pem" ;;
  *" tunnel create "*) [ -s "$FOLDER/cert.pem" ] || exit 1
    echo '{"AccountTag":"a","TunnelSecret":"KEEP-THIS","TunnelID":"%s","Endpoint":""}' > "$FOLDER/credentials.json" ;;
  *" tunnel route dns "*) [ -s "$FOLDER/cert.pem" ] || exit 1; echo "${@: -2}" >> "$S/moved" ;;
  compose*" up "*) [ ! -e "$S/no line" ] || exit 1; echo "$TUNNEL_ID $TUNNEL_FOLDER $SITE_NETWORK" > "$S/running" ;;
  compose*" down") rm "$S/running" ;;
  exec*" test -f /app/beetlesgallery/beetles_app/cloudflare.py") [ ! -e "$S/old site" ] ;;
  inspect*Health*) [ -e "$S/running" ] && echo healthy ;;
  inspect*IPAddress*) echo 172.20.0.9 ;;
  inspect*StartedAt*) echo 2027-01-01T10:00:00.123Z ;;
  inspect*) [ -e "$S/running" ] ;;
esac
""" % TUNNEL
CURL = """
case "$*" in
  *:2000/metrics) printf '# TYPE cloudflared_tunnel_total_requests counter\\ncloudflared_tunnel_total_requests %s\\n' "$(wc -l < "$S/through")" ;;
  *" -d csrfmiddlewaretoken=a-word "*)
    if [ -e "$S/refuses forms" ] || [ -e "$S/refuses forms then" -a -e "$S/moved" ]; then printf 302; else printf 200; fi ;;
  *" -d csrfmiddlewaretoken="*) printf 302 ;;
  */accounts/login/) echo '<input type="hidden" name="csrfmiddlewaretoken" value="a-word">' ;;
  *) if [ -e "$S/down" ] || [ -e "$S/down then" -a -e "$S/moved" ]; then printf 530; exit 0; fi
    if [ -e "$S/moved" ] && [ ! -e "$S/still the old way" ]; then echo "$*" >> "$S/through"; fi
    printf 200 ;;
esac
"""


class TunnelScriptTests(JobOnTheServerCase):
    def setUp(self):
        super().setUp()
        self.state = self.root / "state"
        self.state.mkdir()
        (self.state / "through").touch()
        (self.root / "app" / "scripts").mkdir(parents=True)
        script = (ROOT / "scripts" / "tunnel.sh").read_text(encoding="utf-8").replace("/opt/", f"{self.root}/")
        (self.root / "app" / "scripts" / "tunnel.sh").write_text(script, encoding="utf-8")
        (self.root / "app" / "docker-compose.tunnel.yml").write_text(COMPOSE, encoding="utf-8")
        for name, body in {"docker": DOCKER, "curl": CURL, "id": "echo 0", "chown": "", "sleep": "",
                           "hostname": "echo 192.0.2.10 2001:db8::1"}.items():
            self.program(name, body)

    def folder(self, which="staging"):
        return self.root / "barkandambrosia_tunnel" / which

    def tunnel(self, words, answer="y", **environment):
        """Its exit code and what it said."""
        done = self.run_on_the_server(f"echo '{answer}' | bash /opt/app/scripts/tunnel.sh {words} 2>&1", S=str(self.state),
                                      TUNNEL_WAIT="0", **environment)
        self.assertNotIn("KEEP-THIS", done.stdout)
        return done.returncode, done.stdout

    def moved(self):
        """The addresses that lead to the tunnel now."""
        moved = self.state / "moved"
        return [tuple(line.split()) for line in moved.read_text().splitlines()] if moved.exists() else []

    def called(self, words):
        return [call for call in self.calls.read_text().splitlines() if words in call]

    def test_setup_makes_the_tunnel_once_and_changes_nothing_for_visitors(self):
        code, said = self.tunnel("staging setup")
        self.assertEqual(code, 0, said)
        self.assertIn(f"sign in to Cloudflare, choose {LIVE} and click Authorize", said)
        self.assertIn("The tunnel is connected. Nothing changed for visitors yet", said)
        self.assertEqual((self.state / "running").read_text().split(),
                         [TUNNEL, str(self.folder()), "barkandambrosia-staging_default"])
        self.assertEqual(stat.S_IMODE(self.folder().stat().st_mode), 0o700)
        self.assertEqual(self.tunnel("staging setup")[0], 0)   # again, for a newer version
        self.assertEqual((len(self.called("tunnel create")), len(self.called("compose "))), (1, 2))
        self.assertEqual(self.moved(), [])

    def test_setup_says_so_when_there_is_no_site_or_no_connection(self):
        (self.state / "no line").touch()
        code, said = self.tunnel("live setup")
        self.assertEqual(code, 1)
        self.assertIn("The tunnel has no connection to Cloudflare. Nothing changed for visitors.", said)
        (self.state / "no site").touch()
        self.calls.write_text("")
        self.assertEqual(self.tunnel("live setup"), (1, "The live site does not run here: nothing done.\n"))
        self.assertEqual(self.called("docker run"), [])

    def test_switch_moves_every_address_and_keeps_no_way_into_cloudflare(self):
        for which, addresses in {"staging": [STAGING], "live": [LIVE, f"www.{LIVE}"]}.items():
            with self.subTest(which):
                (self.state / "moved").unlink(missing_ok=True)
                self.tunnel(f"{which} setup")
                code, said = self.tunnel(f"{which} switch")
                self.assertEqual(code, 0, said)
                self.assertEqual(self.moved(), [(TUNNEL, address) for address in addresses])
                self.assertFalse((self.folder(which) / "cert.pem").exists())
                self.assertIn(f"https://{addresses[0]} answers through the tunnel.", said)
                self.assertEqual("Now turn off its rule at Cloudflare" in said, which == "staging")
        self.assertEqual(len(self.called("--overwrite-dns")), 3)   # in one step: an address that is deleted first is gone for a while

    def test_switch_does_nothing_while_something_is_wrong(self):
        self.assertIn("The tunnel is not connected", self.tunnel("staging switch")[1])
        self.tunnel("staging setup")
        for how, words in {"old site": "a version from before the tunnel", "down": "does not answer now"}.items():
            with self.subTest(how):
                (self.state / how).touch()
                code, said = self.tunnel("staging switch")
                self.assertEqual((code, self.moved()), (1, []))
                self.assertIn(words, said)
                (self.state / how).unlink()
        for answer in ("n", ""):
            code, said = self.tunnel("staging switch", answer)
            self.assertEqual((code, self.moved()), (1, []))
            self.assertIn("Nothing done.", said)

    def test_switch_tells_the_way_back_when_visitors_cannot_get_in(self):
        for how, words in {"down then": "still does not answer through the tunnel",
                           "still the old way": "still does not answer through the tunnel",
                           "refuses forms then": "it refuses forms, so nobody can sign in"}.items():
            with self.subTest(how):
                (self.state / "moved").unlink(missing_ok=True)
                self.tunnel("live setup")
                (self.state / how).touch()
                code, said = self.tunnel("live switch")
                (self.state / how).unlink()
                self.assertEqual(code, 1)
                self.assertIn(words, said)
                self.assertIn(f"edit {LIVE} www.{LIVE}: type A, content 192.0.2.10, proxy on.", said.split(words)[1])
        self.program("hostname", "exit 1")
        self.assertIn("content the IP address of this server, proxy on.", self.tunnel("live switch", "n")[1])

    def test_a_form_refused_before_says_nothing_about_the_tunnel(self):
        (self.state / "refuses forms").touch()   # Cloudflare itself may refuse a form that no browser sent
        self.tunnel("staging setup")
        self.assertEqual(self.tunnel("staging switch")[0], 0)

    def test_status_counts_who_came_through_and_warns_before_the_version_is_too_old(self):
        self.assertIn("The tunnel is NOT connected", self.tunnel("live status")[1])
        self.tunnel("live setup")
        self.tunnel("live switch")
        year, month = map(int, re.search(r"cloudflared:(\d+)\.(\d+)\.", COMPOSE).groups())
        for months, warned in {0: False, 9: False, 10: True, 13: True}.items():
            then = year * 12 + month - 1 + months
            self.program("date", f'case "$1" in +%Y) echo {then // 12};; +%m) echo {then % 12 + 1:02};; esac')
            code, said = self.tunnel("live")
            self.assertEqual((code, f"Its version is {months} months old" in said), (0, warned), said)
        self.assertRegex(said, r"The tunnel is connected\.\nRequests that came through it since 2027-01-01 10:00 UTC: [1-9]")
        self.assertIn(f"https://{LIVE} answers.\nhttps://www.{LIVE} answers.\n", said)
        (self.state / "down").touch()
        self.assertIn(f"https://{LIVE} does NOT answer.", self.tunnel("live status")[1])

    def test_stop_asks_first_and_keeps_the_tunnel_for_another_time(self):
        self.tunnel("staging setup")
        self.assertEqual((self.tunnel("staging stop", "n")[0], (self.state / "running").exists()), (1, True))
        self.assertEqual((self.tunnel("staging stop")[0], (self.state / "running").exists()), (0, False))
        self.assertTrue((self.folder() / "credentials.json").exists())

    def test_it_needs_root_and_the_name_of_a_site(self):
        for words in ("", "production setup", "live everything"):
            code, said = self.tunnel(words)
            self.assertEqual(code, 2)
            self.assertIn("sudo bash scripts/tunnel.sh staging setup", said)
        self.program("id", "echo 1000")
        self.assertEqual(self.tunnel("live setup"), (1, "Run as root: sudo bash scripts/tunnel.sh live setup\n"))
        self.assertEqual(self.called("docker"), [])


class TunnelComposeTests(SimpleTestCase):
    def test_it_opens_no_port_and_runs_one_known_version_with_no_rights(self):
        self.assertNotIn("ports:", COMPOSE)
        self.assertRegex(COMPOSE, r"image: cloudflare/cloudflared:\d{4}\.\d+\.\d+@sha256:[0-9a-f]{64}\n")
        self.assertIn("--no-autoupdate", COMPOSE)
        self.assertIn("read_only: true", COMPOSE)
        self.assertIn("cap_drop: [ALL]", COMPOSE)

    def test_a_quiet_connection_to_the_site_is_closed_from_this_side_first(self):
        # Otherwise gunicorn hangs up just when a request is on its way, and a player's answer is lost. gunicorn waits 2 s or longer.
        self.assertEqual(re.search(r"--proxy-keepalive-timeout (\S+)", COMPOSE).group(1), "1s")
        commands = [(ROOT / name).read_text(encoding="utf-8") for name in ("docker-compose.prod.yml", "docker-compose.staging.yml")]
        for seconds in re.findall(r"--keep-alive (\d+)", " ".join(commands)):
            self.assertGreater(int(seconds), 1)


class ClosedPortTests(JobOnTheServerCase):
    """Both firewall scripts with an iptables that only keeps its rules in a file."""
    SCRIPTS = {"prod": 80, "staging": 8080}

    def setUp(self):
        super().setUp()
        for name in ("iptables", "ip6tables"):
            (self.root / name).touch()
            self.program(name, f"""
R="{self.root}/{name}"
case "$1" in
  -N) exit 0 ;;
  -S) [ {name} = iptables ] || [ -e "{self.root}/docker6" ] || [ "$2" = INPUT ] ;;
  -C) grep -qxF -- "$2 ${{*:3}}" "$R" ;;
  -I) printf '%s\\n' "$2 ${{*:4}}" | cat - "$R" > "$R.new"; mv "$R.new" "$R" ;;
  -D) n="$(grep -nxF -- "$2 ${{*:3}}" "$R" | head -1 | cut -d: -f1)"; sed -i "${{n}}d" "$R" ;;
esac""")
        self.program("ip", "echo default via 192.0.2.1 dev eth0 proto static")
        self.program("ipset", "")
        self.program("id", "echo 0")
        self.internet(True)

    def internet(self, there):
        ranges = {"v4": [f"198.51.{n}.0/24" for n in range(15)], "v6": [f"2001:db8:{n}::/48" for n in range(7)]}
        lists = "\n".join(f"  *ips-{kind}) printf '%s\\n' {' '.join(found)} ;;" for kind, found in ranges.items())
        self.program("curl", f'case "$*" in\n{lists}\nesac' if there else "exit 6")

    def firewall(self, which, option=""):
        script = (ROOT / "scripts" / f"{which}_firewall.sh").read_text(encoding="utf-8")
        file = self.root / "firewall.sh"
        file.write_text(script, encoding="utf-8")
        return self.run_on_the_server(f"bash {file} {option}", **{f"{which.upper()}_CLOSED": str(self.root / f"closed {which}")})

    def rules(self):
        return [(name, rule) for name in ("iptables", "ip6tables") for rule in (self.root / name).read_text().splitlines()]

    def for_nobody(self, port):
        """The rules that keep everybody from this port, Cloudflare too."""
        return [rule for rule in self.rules() if re.search(rf"port {port}\b", rule[1]) and "match-set" not in rule[1]]

    def test_closed_means_nobody_also_after_a_reboot_without_internet(self):
        for docker6 in (False, True):   # Docker may filter IPv6 itself
            for which, port in self.SCRIPTS.items():
                with self.subTest(which, docker6=docker6):
                    (self.root / "docker6").touch() if docker6 else (self.root / "docker6").unlink(missing_ok=True)
                    self.assertEqual(self.firewall(which).returncode, 0)
                    self.assertEqual(self.for_nobody(port), [])
                    self.assertEqual(self.firewall(which, "--closed").returncode, 0)
                    closed = self.for_nobody(port)
                    self.assertEqual(len(closed), 3 if docker6 and which == "prod" else 2)
                    self.assertEqual({name for name, _ in closed}, {"iptables", "ip6tables"})
                    all_rules = self.rules()
                    self.firewall(which)   # the systemd unit runs it without an option
                    self.assertEqual(self.rules(), all_rules)
                    for name in ("iptables", "ip6tables"):
                        (self.root / name).write_text("")
                    self.internet(False)
                    self.assertEqual(self.firewall(which).returncode, 0)
                    self.assertEqual(self.for_nobody(port), closed)
                    self.internet(True)
                    self.assertEqual(self.firewall(which, "--open").returncode, 0)
                    self.assertEqual(self.for_nobody(port), [])
                    self.assertTrue(self.rules())
                    self.firewall(which, "--closed")
                    self.assertEqual(self.firewall(which, "--off").returncode, 0)
                    self.assertEqual(self.rules(), [])
                    self.firewall(which)   # systemctl restart: --off, then without an option
                    self.assertEqual(self.for_nobody(port), closed)
                    self.firewall(which, "--open")
                    self.firewall(which, "--off")

    def test_when_it_opens_cloudflares_rule_is_there_first(self):
        for which, port in self.SCRIPTS.items():
            with self.subTest(which):
                self.firewall(which, "--closed")
                self.calls.write_text("")
                self.firewall(which, "--open")
                calls = self.calls.read_text().splitlines()
                added = [n for n, call in enumerate(calls) if re.search(rf" -I .*port {port} .*match-set", call)]
                opened = [n for n, call in enumerate(calls) if re.search(rf" -D .*port {port} ", call)]
                self.assertTrue(added and opened)
                self.assertLess(max(added), min(opened))

    def test_it_stays_closed_when_cloudflares_list_cannot_be_fetched(self):
        for which, port in self.SCRIPTS.items():
            self.firewall(which, "--closed")
            self.internet(False)
            self.assertEqual(self.firewall(which, "--open").returncode, 1)
            self.assertTrue(self.for_nobody(port))
            self.internet(True)


class BehindTheTunnelTests(PageBehaviourCase):
    """Every request comes from the tunnel's own address, and may seem to come by http."""
    TUNNELS = {"REMOTE_ADDR": "172.20.0.9", "HTTP_X_FORWARDED_PROTO": "http", "HTTP_HOST": "testserver"}

    def setUp(self):
        super().setUp()
        cache.clear()

    def visitor(self, address, **headers):
        return Client(**{**self.TUNNELS, "HTTP_CF_CONNECTING_IP": address, **headers})

    def test_people_can_sign_in(self):
        get_user_model().objects.create_user("ada", password="a-good-password")
        for visitor_came_by, signed_in in {"https": True, "http": False}.items():
            with self.subTest(visitor_came_by):
                browser = Client(enforce_csrf_checks=True, **self.TUNNELS, HTTP_ORIGIN="https://testserver",
                                 HTTP_CF_VISITOR='{"scheme":"%s"}' % visitor_came_by)
                browser.get(reverse("login"))
                answer = browser.post(reverse("login"), {"username": "ada", "password": "a-good-password",
                                                         "csrfmiddlewaretoken": browser.cookies["csrftoken"].value})
                self.assertEqual("csrf_retry" in answer.url, not signed_in)
                self.assertEqual("_auth_user_id" in browser.session, signed_in)

    def test_one_visitor_who_asks_too_often_for_access_stops_nobody_else(self):
        def ask(browser, n):
            return browser.post(reverse("request_access"), {
                "name": "Ada Lovelace", "email": f"ada{n}@example.org", "affiliation": "University of Somewhere", "leave_blank": "",
                "username": f"ada{n}", "password1": "Correct-Horse-9-Staple", "password2": "Correct-Horse-9-Staple"})
        for n in range(access.THROTTLE_PER_IP):
            self.assertEqual(ask(self.visitor("192.0.2.1"), n).status_code, 302)
        self.assertContains(ask(self.visitor("192.0.2.1"), 98), "too many requests")
        self.assertRedirects(ask(self.visitor("192.0.2.2"), 99), reverse("request_access_sent"))

    def test_nor_one_who_asks_for_many_new_passwords(self):
        get_user_model().objects.create_user("ada", "ada@example.org", "a-good-password")
        for _ in range(11):
            self.visitor("192.0.2.1").post(reverse("password_reset"), {"email": "ada@example.org"})
        self.assertEqual(len(mail.outbox), 10)
        self.visitor("192.0.2.2").post(reverse("password_reset"), {"email": "ada@example.org"})
        self.assertEqual(len(mail.outbox), 11)

    def test_only_client_ip_reads_where_a_request_comes_from(self):
        package = ROOT / "beetlesgallery"
        readers = {file.name for file in package.rglob("*.py") if "REMOTE_ADDR" in file.read_text(encoding="utf-8")
                   and not file.name.startswith("test_")}
        self.assertEqual(readers, {"auth_sessions.py"})

    def test_nor_one_who_saves_many_photos_on_the_ai_page(self):
        def key(address):
            request = RequestFactory().get("/", **self.TUNNELS, HTTP_CF_CONNECTING_IP=address)
            request.user = mock.Mock(is_authenticated=False)
            return views._hourly_saves(request)[0]
        self.assertEqual(key("192.0.2.1"), key("192.0.2.1"))
        self.assertNotEqual(key("192.0.2.1"), key("192.0.2.2"))
