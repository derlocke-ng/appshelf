project('gearlever',
          version: '1.0.0',
    meson_version: '>= 1.0.0',
  default_options: [ 'warning_level=2',
                   ],
)

i18n = import('i18n')

gnome = import('gnome')



subdir('data')
subdir('src')
subdir('po')

install_data('build-aux/get_appimage_offset.sh',
  install_dir: get_option('bindir'),
  rename: 'get_appimage_offset',
  install_mode: 'rwxr-xr-x',
)

install_data('COPYING', install_dir: join_paths(get_option('datadir'), 'licenses', 'io.github.derlocke_ng.AppShelf'))

gnome.post_install(
  glib_compile_schemas: true,
  gtk_update_icon_cache: true,
  update_desktop_database: true,
)

meson.add_install_script('build-aux/meson/postinstall.py')
