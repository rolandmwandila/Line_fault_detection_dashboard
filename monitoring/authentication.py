from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import AuthenticationForm

from .models import Worker


def report_operator_details(user):
    if not user.is_authenticated:
        return '', ''

    username = user.get_username().upper()
    full_name = user.get_full_name().strip()
    worker = Worker.objects.filter(user=user).first()
    if worker is None:
        worker = Worker.objects.filter(
            first_name__iexact=user.first_name,
            last_name__iexact=user.last_name,
        ).first()
    if worker is None:
        worker = Worker.objects.filter(worker_id__iexact=username).first()
    if worker:
        return f'{worker.first_name} {worker.last_name}', worker.worker_id

    worker_id = (
        getattr(user, 'worker_id', '')
        or getattr(user, 'employee_id', '')
        or getattr(user, 'staff_id', '')
    )
    return full_name or user.get_username(), str(worker_id)


class WorkerIdAuthenticationForm(AuthenticationForm):
    username = forms.CharField(label='Worker ID', max_length=254)

    def clean(self):
        worker_id = self.cleaned_data.get('username', '').strip().upper()
        worker = Worker.objects.filter(worker_id__iexact=worker_id).first()
        if worker is None:
            raise self.get_invalid_login_error()

        user_model = get_user_model()
        users = user_model._default_manager.filter(is_active=True)
        if worker.user_id:
            if not worker.user.is_active:
                raise self.get_invalid_login_error()
            user = worker.user
        else:
            user = None
        if user is None:
            user = users.filter(username__iexact=worker_id).first()
        if user is None:
            matches = list(users.filter(
                first_name__iexact=worker.first_name,
                last_name__iexact=worker.last_name,
            )[:2])
            if len(matches) != 1:
                raise self.get_invalid_login_error()
            user = matches[0]

        self.cleaned_data['username'] = user.get_username()
        return super().clean()
