# The finished Linux app in a Fedora package. Fedora adds what the window needs. Built by build_rpm.sh.
%global __os_install_post %{nil}
%global debug_package %{nil}
%global _build_id_links none
%global _buildhost aikb
Name:           aikb
Version:        %{app_version}
Release:        1
Summary:        One shared memory for your AI assistants
License:        MIT
URL:            https://github.com/mcglothi/ai-knowledge-base
Vendor:         AIKB
AutoReqProv:    no
Requires:       webkit2gtk4.1 gtk3 glib2 hicolor-icon-theme
Recommends:     git

%description
AIKB gives your AI assistants one shared memory, in plain files on your computer.
This is a beta version, for testing. Removing it leaves your AIKB folder as it is.

%install
mkdir -p %{buildroot}/opt/aikb %{buildroot}%{_bindir} %{buildroot}%{_datadir}/applications %{buildroot}%{_datadir}/icons/hicolor/256x256/apps
cp -a %{app_folder}/AIKB %{app_folder}/_internal %{app_folder}/aikb.png %{buildroot}/opt/aikb/
printf '#!/bin/sh\nexec /opt/aikb/AIKB "$@"\n' > %{buildroot}%{_bindir}/aikb
cp -a %{app_folder}/aikb.png %{buildroot}%{_datadir}/icons/hicolor/256x256/apps/aikb.png
cat > %{buildroot}%{_datadir}/applications/aikb.desktop <<D
[Desktop Entry]
Version=1.0
Type=Application
Name=AIKB
Comment=One shared memory for your AI assistants
Exec=/usr/bin/aikb
Icon=aikb
Terminal=false
StartupWMClass=AIKB
Categories=Utility;
D
chmod -R u=rwX,go=rX %{buildroot}
chmod 755 %{buildroot}%{_bindir}/aikb

%files
%defattr(-,root,root,-)
/opt/aikb
%{_bindir}/aikb
%{_datadir}/applications/aikb.desktop
%{_datadir}/icons/hicolor/256x256/apps/aikb.png
