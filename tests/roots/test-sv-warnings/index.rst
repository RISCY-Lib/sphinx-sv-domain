Warning Cases
=============

Duplicate object
----------------

.. sv:module:: dup_mod

.. sv:module:: dup_mod

Dangling cross reference
------------------------

This points nowhere: :sv:module:`does_not_exist`.

Autodoc of a missing unit
-------------------------

.. sv:automodule:: nonexistent_module

Autodoc with two source variants
--------------------------------

.. sv:automodule:: variant

.. sv:automodule:: pinned
   :file: rtl/b.sv
