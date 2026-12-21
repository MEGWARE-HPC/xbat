---
title: Configuration Folders
description: Organize, share, and manage configurations
---

::Headline

## Folder Structure

::

The Configuration Folder System allows you to organize your job configurations in a hierarchical folder structure.

Each user has their own Home folder, which serves as the root of their personal configuration hierarchy.

You can create subfolders to organize configurations according to projects, applications, or other requirements.

Configurations are always associated with a folder belonging to their owner.

::Headline

## Managing Configurations

::

The following operations are available in the configuration browser, depending on your permissions:

- **New Configuration**: Create a configuration in the currently selected folder within your own folder structure.
- **New Folder**: Create a folder within your own folder structure.
- **Rename**: Rename configurations or folders.
- **Move**: Move configurations to another folder within the owner's folder structure.
- **Share**: Share configurations with one or more projects.
- **Duplicate**: Create a private copy of an existing configuration.
- **Delete**: Delete configurations or folders.
- **Export Backup**: Export configurations and their folder structure to a JSON backup file.
- **Restore Backup**: Restore configurations and their folder structure from a JSON backup file.

Managers and admins can also create top-level folders owned by themselves from the `All Folders` view.

::Banner{type="warning"}
Deleting a folder also deletes all its subfolders and the
configurations contained within the entire folder hierarchy.
::

::Headline

## Sharing Configurations

::

Configurations can be shared with one or more projects.

Regular users can share their own configurations with projects they belong to. Managers and admins can manage sharing settings for configurations owned by any user.

Regular users who belong to a project with access to a shared configuration can:

- View the configuration.
- Launch benchmarks using the configuration.
- Edit the configuration contents.
- Duplicate the configuration into their own Home folder.

Project members cannot move or delete the original configuration, change its sharing scope, or modify its ownership.

These management operations remain restricted to the configuration owner and privileged users.

See [Projects](/docs/user/projects) for more information about project-based sharing.

::Headline

## Duplicating Configurations

::

Regular users, managers, and admins can duplicate any configuration they have access to, including configurations shared with their projects.

A duplicate:

- Is initially opened as a new, unsaved configuration.
- Is placed in the current user's Home folder by default.
- Becomes owned by the current user when saved.
- Is private by default.
- Does not inherit the original configuration's project-sharing settings.

The original configuration remains unchanged.

You can select a different folder within your own folder structure, modify the duplicate, and configure its project-sharing settings before saving it.

::Headline

## Permissions

::

Configuration and folder operations depend on the user's role, ownership, and project membership.

The following table describes the permissions of regular users acting as configuration owners or project members, as well as privileged users.

| Operation                   | Owner                       | Project Member              | Manager / Admin                              |
| --------------------------- | --------------------------- | --------------------------- | -------------------------------------------- |
| View configuration          | Yes                         | If shared with a project    | Yes                                          |
| Launch benchmark            | Yes                         | If shared with a project    | Manager only                                 |
| Edit configuration contents | Yes                         | If shared with a project    | Yes                                          |
| Rename configuration        | Yes                         | If shared with a project    | Yes                                          |
| Duplicate configuration     | Yes                         | If shared with a project    | Yes                                          |
| Change sharing settings     | Own projects                | No                          | All projects                                 |
| Move configuration          | Within own folder structure | No                          | Within the original owner's folder structure |
| Delete configuration        | Own configurations          | No                          | All configurations                           |
| Create configurations       | Within own folder structure | Within own folder structure | Within own folder structure                  |
| Create folders              | Within own folder structure | Within own folder structure | Own folders, including top-level folders     |
| Rename folders              | Own folders                 | No                          | All folders                                  |
| Delete folders              | Own folders                 | No                          | All folders                                  |

Managers and admins can view, edit, and manage configurations and folders belonging to other users, regardless of project sharing settings.

Editing or moving an existing configuration does not change its ownership. Newly created and duplicated configurations belong to the user who creates them.

::Banner{type="info"}
Guest accounts have read-only access to accessible configurations.

Demo accounts can explore the Configuration Editor and temporarily modify their own configurations or configurations shared with accessible projects. However, these modifications cannot be saved.

Neither Guest nor Demo accounts can create, duplicate, move, share, or delete configurations and folders.
::

::Headline

## Backup and Restore

::

Configurations and their folder structure can be exported to a JSON backup file using `Export Backup` in the configuration browser.

Use `Restore Backup` to import a previously exported backup.

Regular users can export their own configurations and restore configurations into their own folder structure.

Managers and admins can choose between the following scopes:

- **My Configurations**: Export or restore configurations belonging to the current user.
- **Specific user**: Export configurations belonging to a selected user or restore configurations into that user's folder structure.
- **All users (preserve owners)**: Export configurations belonging to all users or restore configurations while preserving their original ownership.

When restoring a backup, you can choose how naming conflicts are handled:

- **Overwrite**: Replace existing configurations with matching names and update matching folders.
- **Rename**: Restore conflicting configurations and folders under new, unique names.
- **Skip**: Skip conflicting configurations and reuse matching folders.

By default, the `Rename` strategy is selected.

Project-sharing settings are preserved when restoring with the `All users (preserve owners)` option. For other restore scopes, restored configurations are private by default.

After restoration, a summary is displayed indicating which configurations and folders were created, renamed, overwritten, skipped, or merged.

::Banner{type="warning"}
Configuration backup files may contain sensitive information from job scripts and configuration variables. Store and handle these files securely.

Review the selected restore scope and conflict strategy carefully before restoring a backup.
::
