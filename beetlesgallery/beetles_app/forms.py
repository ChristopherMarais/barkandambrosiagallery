from django import forms
from django.contrib.auth.forms import UserChangeForm, UserCreationForm, PasswordChangeForm
from django.contrib.auth import get_user_model


User = get_user_model()


def validate_unique_email(raw_email, *, exclude_user_id=None):
    """Normalize an email address and enforce one unique non-blank email per user (case-insensitive)."""
    email = (raw_email or "").strip().lower()
    if not email:
        return ""
    qs = User.objects.filter(email__iexact=email)
    if exclude_user_id is not None:
        qs = qs.exclude(pk=exclude_user_id)
    if qs.exists():
        raise forms.ValidationError("An account with this email already exists.")
    return email

# A grey box that turns darker grey while typing in it. (The old "border-stroke" had no colour defined and
# old focus border colour, "primary", is white, so a focused box, like the autofocused Username, lost its border.) Tailwind
# only scans templates, so use classes that templates use too. The focus ring is the site's own (site-focus, #618:
# 2px gray-600, 2px offset, the :focus-visible rule in input.css), so no outline or ring class here hides or
# replaces it, and no browser falls back to its own default (amber/orange) outline on the autofocused Username field.
TAILWIND_INPUT = (
    "w-full rounded-lg border border-gray-300 bg-transparent "
    "py-4 pl-6 pr-10 "
    "focus:border-gray-500 "
    "dark:border-form-strokedark dark:bg-form-input"
)

class ProfileForm(forms.ModelForm):
    class Meta:
        model = User
        fields = ["first_name", "last_name"]
        widgets = {
            "first_name": forms.TextInput(attrs={"class": TAILWIND_INPUT, "placeholder": "First name", "autocomplete": "given-name"}),
            "last_name": forms.TextInput(attrs={"class": TAILWIND_INPUT, "placeholder": "Last name", "autocomplete": "family-name"}),
        }

class TailwindUserCreationForm(UserCreationForm):
    # These fields ensure the widgets render with the correct Tailwind classes
    username = forms.CharField(
        widget=forms.TextInput(attrs={"class": TAILWIND_INPUT, "placeholder": "Choose a username", "autocomplete": "username", "autofocus": "autofocus"})
    )
    email = forms.EmailField(
        required=False,
        widget=forms.EmailInput(attrs={"class": TAILWIND_INPUT, "placeholder": "Email (optional)", "autocomplete": "email"}),
    )
    password1 = forms.CharField(
        widget=forms.PasswordInput(attrs={"class": TAILWIND_INPUT, "placeholder": "Password", "autocomplete": "new-password"})
    )
    password2 = forms.CharField(
        widget=forms.PasswordInput(attrs={"class": TAILWIND_INPUT, "placeholder": "Re-type password", "autocomplete": "new-password"})
    )

    class Meta:
        model = User
        fields = ("username", "email")

    def clean_email(self):
        return validate_unique_email(self.cleaned_data.get("email", ""))


class UniqueEmailAdminUserCreationForm(UserCreationForm):
    def clean_email(self):
        return validate_unique_email(self.cleaned_data.get("email", ""))


class UniqueEmailUserChangeForm(UserChangeForm):
    def clean_email(self):
        return validate_unique_email(
            self.cleaned_data.get("email", ""),
            exclude_user_id=self.instance.pk if self.instance else None,
        )

class PasswordChangeFormStyled(PasswordChangeForm):
    """Same form as Django’s, but with visible, styled inputs."""
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        placeholders = {
            "old_password": "Current password",
            "new_password1": "New password",
            "new_password2": "Re-type new password",
        }
        for name, field in self.fields.items():
            field.widget.attrs.update({
                "class": TAILWIND_INPUT,
                "placeholder": placeholders.get(name, ""),
                "autocomplete": "new-password" if name != "old_password" else "current-password",
            })

class ValidSpeciesUploadForm(forms.Form):
    csv_file = forms.FileField(
        label="valid_species.csv",
        help_text="UTF-8 CSV with required headers."
    )
    label = forms.CharField(
        label="Reference label",
        required=False,
        help_text='Shown to users (e.g., "2025-10-14 18:58 UTC"). Leave blank to use file mtime.'
    )

class DescribedNamesUploadForm(forms.Form):
    csv_file = forms.FileField(
        label="described_names.csv",
        help_text="UTF-8 CSV with required headers."
    )
    label = forms.CharField(
        label="Reference label",
        required=False,
        help_text='Shown to users (e.g., "2025-10-14 18:58 UTC"). Leave blank to use file mtime.'
    )

class UpdateBatchUploadForm(forms.Form):
    file = forms.FileField(
        label="Upload CSV file",
        help_text="Must include a header row. Blank cells mean 'no change'.",
        widget=forms.ClearableFileInput(attrs={"class": TAILWIND_INPUT, "accept": ".csv"}),
    )

    def clean_file(self):
        f = self.cleaned_data["file"]
        name = (f.name or "").lower()
        if not name.endswith(".csv"):
            raise forms.ValidationError("Please upload a .csv file.")
        # Optional: 10 MB size guard
        if getattr(f, "size", 0) > 10 * 1024 * 1024:
            raise forms.ValidationError("File is too large (max 10 MB).")
        return f

class AccessRequestForm(forms.Form):
    """The Sign up form; signed in, it asks for more access with a short note (see beetles_app/access.py)."""

    name = forms.CharField(label="Your name", max_length=200)
    email = forms.EmailField(label="Email", max_length=254)
    affiliation = forms.CharField(label="Institution or affiliation", max_length=200)
    # Signed in only: what they would like to help with, in their own words. Signing up asks nothing of the sort:
    # every account gets the same read-and-download access (areas.BASIC_AREAS).
    reason = forms.CharField(label="What would you like to help with?", max_length=2000,
                             widget=forms.Textarea(attrs={"rows": 4}))
    # Someone without an account chooses their own (they are left out when asking while signed in).
    username = forms.CharField(label="Username", max_length=150, required=False)
    password1 = forms.CharField(label="Password", widget=forms.PasswordInput, required=False)
    password2 = forms.CharField(label="Confirm password", widget=forms.PasswordInput, required=False)
    # Hidden from people; a bot that fills every field fills this one too.
    leave_blank = forms.CharField(required=False, widget=forms.TextInput(attrs={"tabindex": "-1", "autocomplete": "off"}))

    def __init__(self, *args, signed_in=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.signed_in = signed_in
        for name in (("username", "password1", "password2") if signed_in else ("reason",)):
            del self.fields[name]

    def clean_username(self):
        username = self.cleaned_data.get("username", "").strip()
        if not username:
            raise forms.ValidationError("Choose a username.")
        User.username_validator(username)
        if User.objects.filter(username__iexact=username).exists():
            raise forms.ValidationError("That username is taken. Please choose another.")
        return username

    def clean(self):
        data = super().clean()
        if self.signed_in:
            return data
        email, p1, p2 = data.get("email"), data.get("password1"), data.get("password2")
        if email:
            existing = list(User.objects.filter(email__iexact=email).values_list("pk", "is_active"))
            if existing:
                from .models import AccessRequest
                ids = [pk for pk, _ in existing]
                all_inactive = all(not active for _, active in existing)
                has_unconfirmed_pending = all_inactive and AccessRequest.objects.filter(
                    user_id__in=ids,
                    status=AccessRequest.Status.PENDING,
                    email_verified_at__isnull=True,
                ).exists()
                if not has_unconfirmed_pending:
                    self.add_error(
                        "email",
                        'An account with this email already exists. Sign in, or use "Forgot password?" on the sign-in page.',
                    )
        if not p1:
            self.add_error("password1", "Choose a password.")
        elif p1 != p2:
            self.add_error("password2", "The two passwords do not match.")
        else:
            from django.contrib.auth.password_validation import validate_password
            try:
                validate_password(p1, User(username=data.get("username", ""), email=email or ""))
            except forms.ValidationError as exc:
                self.add_error("password1", exc)
        return data

    def clean_name(self):
        return " ".join(self.cleaned_data["name"].split())  # one line: it goes in an email subject

    def clean_email(self):
        return self.cleaned_data["email"].strip().lower()

    def clean_affiliation(self):
        return " ".join(self.cleaned_data["affiliation"].split())
