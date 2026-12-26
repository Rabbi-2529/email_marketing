from django.contrib.auth.views import LogoutView, PasswordResetDoneView
from django.urls import path

from apps.core.access import company_page, public, signed_in

from . import views

app_name = "accounts"

team = company_page("team.manage")

urlpatterns = [
    path("login/", public(views.LoginView.as_view()), name="login"),
    path("logout/", public(LogoutView.as_view()), name="logout"),
    path("password/reset/", public(views.PasswordResetView.as_view()), name="password_reset"),
    path(
        "password/reset/sent/",
        public(PasswordResetDoneView.as_view(template_name="accounts/password_reset_done.html")),
        name="password_reset_done",
    ),
    path(
        "password/set/<uidb64>/<token>/",
        public(views.PasswordResetConfirmView.as_view()),
        name="password_reset_confirm",
    ),
    path("profile/", signed_in(views.profile), name="profile"),
    path("profile/theme/", signed_in(views.set_theme), name="theme"),
    path(
        "profile/password/", signed_in(views.PasswordChangeView.as_view()), name="password_change"
    ),
    path("app/team/", team(views.TeamView.as_view()), name="team"),
    path("app/team/add/", team(views.member_add), name="member_add"),
    path("app/team/<int:pk>/", team(views.member_edit), name="member_edit"),
    path("app/team/<int:pk>/invite/", team(views.member_invite_again), name="member_invite"),
    path("app/team/<int:pk>/withdraw/", team(views.member_withdraw), name="member_withdraw"),
    path(
        "app/activity/",
        company_page("activity.view")(views.ActivityView.as_view()),
        name="activity",
    ),
]
