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

The following operations are available in the configuration browser:

- **New Configuration**: Create a configuration in the currently selected folder within your own folder structure.
- **New Folder**: Create a subfolder in your own folder structure.
- **Rename**: Rename configurations or folders according to your permissions.
- **Move**: Move configurations to another folder within the owner's folder structure.
- **Share**: Share configurations with one or more projects.
- **Duplicate**: Create a private copy of an existing configuration.
- **Delete**: Delete configurations or folders according to your permissions.

::Banner{type="warning"}
Deleting a folder also deletes all its subfolders and the
configurations contained within the entire folder hierarchy.
::

::Headline

## Sharing Configurations

::

Configurations can be shared with one or more projects.

Users who belong to a project with access to a shared configuration can:

- View the configuration.
- Launch benchmarks using the configuration.
- Edit the configuration contents.

Project members cannot change the folder location or sharing scope of configurations owned by other users.

The configuration owner retains control over these operations.

See [Projects](/docs/user/projects) for more information about project-based sharing.

::Headline

## Duplicating Configurations

::

You can duplicate any configuration that you have access to, including configurations shared with your projects.

A duplicate:

- Is created in your own Home folder.
- Becomes owned by the current user.
- Is private by default.
- Does not inherit the original configuration's project-sharing settings.

The original configuration remains unchanged.

You can configure project sharing for the duplicate separately.

::Headline

## Permissions

::

Configuration and folder operations depend on the user's role and ownership.

| Operation                   | Owner                       | Project Member              | Manager / Admin                              |
| --------------------------- | --------------------------- | --------------------------- | -------------------------------------------- |
| View configuration          | Yes                         | If shared with a project    | Yes                                          |
| Launch shared configuration | Yes                         | If shared with a project    | Yes                                          |
| Edit configuration contents | Yes                         | If shared with a project    | Yes                                          |
| Rename configuration        | Yes                         | If shared with a project    | Yes                                          |
| Change sharing settings     | Yes                         | No                          | Yes                                          |
| Move configuration          | Within own folder structure | No                          | Within the original owner's folder structure |
| Delete configuration        | Own configurations          | No                          | All configurations                           |
| Create configurations       | Within own folder structure | Within own folder structure | Within own folder structure                  |
| Create folders              | Within own folder structure | Within own folder structure | Within own folder structure                  |
| Rename folders              | Own folders                 | No                          | All folders                                  |
| Delete folders              | Own folders                 | No                          | All folders                                  |

Managers and admins can manage configurations and folders belonging to other users.

However, newly created configurations and folders must belong to their creator's own folder structure.

::Banner{type="info"}
Guest and Demo accounts have read-only access to configurations and cannot perform configuration management operations.
::
