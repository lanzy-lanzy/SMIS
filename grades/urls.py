from django.urls import path
from . import views

app_name = 'grades'

urlpatterns = [
    path('', views.grade_list, name='grade_list'),
    path('encode/<int:assignment_pk>/', views.grade_encode, name='grade_encode'),
    path('save/<int:assignment_pk>/', views.grade_save, name='grade_save'),
    path('encode-select/', views.grade_encode_select, name='grade_encode_select'),
    path('encode-all/', views.grade_encode_all, name='grade_encode_all'),
    path('save-all/', views.grade_save_all, name='grade_save_all'),
    path('submissions/', views.submission_list, name='submission_list'),
    path('submissions/bulk-approve/', views.submission_bulk_approve, name='submission_bulk_approve'),
    path('submissions/<int:pk>/validate/', views.submission_validate, name='submission_validate'),
    path('submissions/<int:pk>/delete/', views.submission_delete, name='submission_delete'),
    path('export/', views.grade_export, name='grade_export'),
    path('transmutation/', views.transmutation_table, name='transmutation_table'),
    path('transmutation/create/', views.transmutation_band_create, name='transmutation_band_create'),
    path('transmutation/<int:pk>/edit/', views.transmutation_band_edit, name='transmutation_band_edit'),
    path('transmutation/<int:pk>/delete/', views.transmutation_band_delete, name='transmutation_band_delete'),
    path('transmutation/reset/', views.transmutation_reset, name='transmutation_reset'),
    path('encode-modal/', views.encode_modal, name='encode_modal'),
]
